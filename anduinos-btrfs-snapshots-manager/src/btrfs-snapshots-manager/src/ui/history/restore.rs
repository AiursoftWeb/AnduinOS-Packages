use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

use gtk::gio;
use gtk::prelude::FileExt;

use crate::dbus_client::SnapshotsManagerHelperClient;
use crate::ui::history::model::{join_relative, unique_dir_destination, unique_file_destination};
use crate::ui::history::{BrowserScope, export_file, list_files};

#[derive(Clone, Debug)]
pub struct RestoreItem {
    pub relative_path: String,
    pub name: String,
    pub is_directory: bool,
    /// Optional per-item snapshot override (used when batch-restoring deleted files
    /// last seen across different snapshots).
    pub snapshot_id: Option<String>,
}

#[derive(Clone, Debug)]
pub enum RestoreTarget {
    /// Restore directly into the caller's real Home folder at the matching
    /// relative parent directory (non-overwriting copy if the file still exists,
    /// original filename if deleted). Only valid for `BrowserScope::Home`.
    OriginalHomeFolder {
        home_dir: PathBuf,
        timestamp_tag: String,
    },
    /// Restore into a user-selected directory (with non-overwriting copy naming).
    ChosenDirectory {
        destination_dir: PathBuf,
        timestamp_tag: String,
    },
    /// Restore a single file to an explicit chosen path (Save As dialog).
    ExplicitFilePath { destination: PathBuf },
}

#[derive(Clone, Debug)]
pub struct RestoreProgress {
    pub completed: usize,
    pub total: usize,
    pub current_name: String,
}

#[derive(Clone, Debug)]
pub struct RestoreOutcome {
    pub restored_paths: Vec<PathBuf>,
    pub cancelled: bool,
    pub error: Option<String>,
}

pub struct StoppableReader<R> {
    inner: R,
    cancel: Arc<AtomicBool>,
}

impl<R> StoppableReader<R> {
    pub fn new(inner: R, cancel: Arc<AtomicBool>) -> Self {
        Self { inner, cancel }
    }
}

impl<R: Read> Read for StoppableReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.cancel.load(Ordering::Relaxed) {
            return Err(io::Error::other("Recovery cancelled"));
        }
        self.inner.read(buf)
    }
}

pub fn execute_batch_restore<F>(
    scope: BrowserScope,
    snapshot_id: &str,
    items: &[RestoreItem],
    target: &RestoreTarget,
    cancel: Arc<AtomicBool>,
    mut on_progress: F,
) -> RestoreOutcome
where
    F: FnMut(RestoreProgress),
{
    let total = items.len();
    let mut restored_paths = Vec::new();
    let client = match SnapshotsManagerHelperClient::new() {
        Ok(client) => client,
        Err(error) => {
            return RestoreOutcome {
                restored_paths,
                cancelled: false,
                error: Some(error.to_string()),
            };
        }
    };
    let scope = match scope.authorize_export(&client, snapshot_id) {
        Ok(scope) => scope,
        Err(error) => {
            return RestoreOutcome {
                restored_paths,
                cancelled: false,
                error: Some(error.to_string()),
            };
        }
    };

    for (index, item) in items.iter().enumerate() {
        if cancel.load(Ordering::Relaxed) {
            return RestoreOutcome {
                restored_paths,
                cancelled: true,
                error: None,
            };
        }
        on_progress(RestoreProgress {
            completed: index,
            total,
            current_name: item.name.clone(),
        });

        let item_snapshot_id = item.snapshot_id.as_deref().unwrap_or(snapshot_id);
        let step_result = if item.is_directory {
            let destination = match target {
                RestoreTarget::OriginalHomeFolder { home_dir, .. } => {
                    let parent_rel = Path::new(&item.relative_path)
                        .parent()
                        .unwrap_or_else(|| Path::new(""));
                    let parent_dir = home_dir.join(parent_rel);
                    if let Err(error) = std::fs::create_dir_all(&parent_dir) {
                        return RestoreOutcome {
                            restored_paths,
                            cancelled: false,
                            error: Some(error.to_string()),
                        };
                    }
                    unique_dir_destination(&parent_dir, &item.name)
                }
                RestoreTarget::ChosenDirectory {
                    destination_dir, ..
                } => unique_dir_destination(destination_dir, &item.name),
                RestoreTarget::ExplicitFilePath { destination } => destination.clone(),
            };
            restore_directory_cancellable(
                &client,
                &scope,
                item_snapshot_id,
                &item.relative_path,
                &destination,
                Arc::clone(&cancel),
            )
            .map(|()| destination)
        } else {
            let destination = match target {
                RestoreTarget::OriginalHomeFolder {
                    home_dir,
                    timestamp_tag,
                } => {
                    let parent_rel = Path::new(&item.relative_path)
                        .parent()
                        .unwrap_or_else(|| Path::new(""));
                    let parent_dir = home_dir.join(parent_rel);
                    if let Err(error) = std::fs::create_dir_all(&parent_dir) {
                        return RestoreOutcome {
                            restored_paths,
                            cancelled: false,
                            error: Some(error.to_string()),
                        };
                    }
                    unique_file_destination(&parent_dir, &item.name, timestamp_tag)
                }
                RestoreTarget::ChosenDirectory {
                    destination_dir,
                    timestamp_tag,
                } => unique_file_destination(destination_dir, &item.name, timestamp_tag),
                RestoreTarget::ExplicitFilePath { destination } => destination.clone(),
            };
            export_file(
                &client,
                &scope,
                item_snapshot_id.to_string(),
                item.relative_path.clone(),
            )
            .and_then(|source| {
                let mut reader = StoppableReader::new(source, Arc::clone(&cancel));
                write_recovered_file(&mut reader, &destination)
            })
            .map(|()| destination)
        };

        match step_result {
            Ok(path) => restored_paths.push(path),
            Err(_) if cancel.load(Ordering::Relaxed) => {
                return RestoreOutcome {
                    restored_paths,
                    cancelled: true,
                    error: None,
                };
            }
            Err(error) => {
                return RestoreOutcome {
                    restored_paths,
                    cancelled: false,
                    error: Some(error.to_string()),
                };
            }
        }
    }

    on_progress(RestoreProgress {
        completed: total,
        total,
        current_name: String::new(),
    });
    RestoreOutcome {
        restored_paths,
        cancelled: false,
        error: None,
    }
}

/// Verify that an explicit in-place overwrite target (`Replace Current…`) is a regular
/// personal file rather than a symlink or directory.
pub fn ensure_safe_replace_target(destination: &Path) -> anyhow::Result<()> {
    match std::fs::symlink_metadata(destination) {
        Ok(meta) => {
            anyhow::ensure!(
                !meta.file_type().is_symlink(),
                "Cannot replace a symbolic link in place. Use Save As or Restore as Copy instead."
            );
            anyhow::ensure!(
                meta.is_file(),
                "Only regular files can be replaced in place."
            );
            Ok(())
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.into()),
    }
}

pub fn write_recovered_file(source: &mut impl Read, destination: &Path) -> anyhow::Result<()> {
    let parent = destination
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let (temporary, mut output) = create_recovery_temp_file(destination)?;
    let result = (|| -> anyhow::Result<()> {
        std::io::copy(source, &mut output)?;
        output.flush()?;
        output.sync_all()?;
        drop(output);
        std::fs::rename(&temporary, destination)?;
        std::fs::File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&temporary);
    }
    result
}

fn create_recovery_temp_file(destination: &Path) -> anyhow::Result<(PathBuf, std::fs::File)> {
    static NEXT_TEMPORARY: AtomicU64 = AtomicU64::new(0);

    let parent = destination
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let leaf = destination
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or("recovered-file");
    for _ in 0..1_024 {
        let sequence = NEXT_TEMPORARY.fetch_add(1, Ordering::Relaxed);
        let temporary = parent.join(format!(
            ".{leaf}.anduinos-btrfs-snapshots-manager-{}-{sequence}.tmp",
            std::process::id()
        ));
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temporary)
        {
            Ok(file) => return Ok((temporary, file)),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error.into()),
        }
    }
    anyhow::bail!("Could not allocate a temporary recovery file")
}

pub fn restore_directory_cancellable(
    client: &SnapshotsManagerHelperClient,
    scope: &BrowserScope,
    snapshot_id: &str,
    relative: &str,
    destination: &Path,
    cancel: Arc<AtomicBool>,
) -> anyhow::Result<()> {
    let mut recovered_entries = 0usize;
    std::fs::create_dir(destination)?;
    let result = restore_directory_bounded(
        client,
        scope,
        snapshot_id,
        relative,
        destination,
        0,
        &mut recovered_entries,
        &cancel,
    );
    if let Err(error) = result {
        return match std::fs::remove_dir_all(destination) {
            Ok(()) => Err(error),
            Err(cleanup) => Err(anyhow::anyhow!(
                "{error}; could not remove the incomplete recovery folder: {cleanup}"
            )),
        };
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn restore_directory_bounded(
    client: &SnapshotsManagerHelperClient,
    scope: &BrowserScope,
    snapshot_id: &str,
    relative: &str,
    destination: &Path,
    depth: usize,
    recovered_entries: &mut usize,
    cancel: &Arc<AtomicBool>,
) -> anyhow::Result<()> {
    const MAX_RECOVERY_DEPTH: usize = 256;
    const MAX_RECOVERY_ENTRIES: usize = 100_000;
    anyhow::ensure!(
        !cancel.load(Ordering::Relaxed),
        "Recovery cancelled"
    );
    anyhow::ensure!(
        depth <= MAX_RECOVERY_DEPTH,
        "Historical folder exceeds the recovery depth limit"
    );
    for entry in list_files(
        client,
        scope,
        snapshot_id.to_string(),
        relative.to_string(),
    )? {
        anyhow::ensure!(
            !cancel.load(Ordering::Relaxed),
            "Recovery cancelled"
        );
        *recovered_entries = recovered_entries.saturating_add(1);
        anyhow::ensure!(
            *recovered_entries <= MAX_RECOVERY_ENTRIES,
            "Historical folder exceeds the recovery entry limit"
        );
        let source = join_relative(relative, &entry.name);
        let target = destination.join(&entry.name);
        if entry.kind == "directory" {
            std::fs::create_dir(&target)?;
            restore_directory_bounded(
                client,
                scope,
                snapshot_id,
                &source,
                &target,
                depth + 1,
                recovered_entries,
                cancel,
            )?;
        } else {
            let input = export_file(client, scope, snapshot_id.to_string(), source)?;
            let mut reader = StoppableReader::new(input, Arc::clone(cancel));
            let mut output = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
                .open(&target)?;
            std::io::copy(&mut reader, &mut output)?;
            output.flush()?;
            output.sync_all()?;
        }
    }
    std::fs::File::open(destination)?.sync_all()?;
    Ok(())
}

/// Reveal recovered files directly inside GNOME Files (Nautilus) via
/// `org.freedesktop.FileManager1.ShowItems`, falling back to launching the
/// parent folder if the D-Bus file manager interface is unavailable.
pub fn reveal_in_file_manager(paths: &[PathBuf]) -> anyhow::Result<()> {
    if paths.is_empty() {
        return Ok(());
    }
    let uris: Vec<String> = paths
        .iter()
        .map(|path| gio::File::for_path(path).uri().to_string())
        .collect();

    if let Ok(connection) = zbus::blocking::Connection::session()
        && let Ok(proxy) = zbus::blocking::Proxy::new(
            &connection,
            "org.freedesktop.FileManager1",
            "/org/freedesktop/FileManager1",
            "org.freedesktop.FileManager1",
        )
        && proxy.call::<_, _, ()>("ShowItems", &(uris.clone(), "")).is_ok()
    {
        return Ok(());
    }

    let folder = paths[0]
        .parent()
        .filter(|parent| parent.is_dir())
        .unwrap_or(&paths[0]);
    let folder_uri = gio::File::for_path(folder).uri();
    gio::AppInfo::launch_default_for_uri(&folder_uri, None::<&gio::AppLaunchContext>)
        .map_err(|error| anyhow::anyhow!("Could not open recovered folder: {error}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    struct FailingReader {
        emitted: bool,
    }

    impl Read for FailingReader {
        fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
            if self.emitted {
                return Err(io::Error::other("injected failure"));
            }
            self.emitted = true;
            let partial = b"partial";
            buffer[..partial.len()].copy_from_slice(partial);
            Ok(partial.len())
        }
    }

    #[test]
    fn failed_file_recovery_preserves_the_existing_destination() {
        let directory = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-failed-file-recovery-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&directory).unwrap();
        let destination = directory.join("document.txt");
        std::fs::write(&destination, b"original").unwrap();

        let result = write_recovered_file(&mut FailingReader { emitted: false }, &destination);

        assert!(result.is_err());
        assert_eq!(std::fs::read(&destination).unwrap(), b"original");
        assert_eq!(std::fs::read_dir(&directory).unwrap().count(), 1);
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn cancelled_file_recovery_cleans_up_temp_file_and_preserves_destination() {
        let directory = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-cancelled-file-recovery-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&directory).unwrap();
        let destination = directory.join("document.txt");
        std::fs::write(&destination, b"original").unwrap();

        let cancel = Arc::new(AtomicBool::new(true));
        let mut reader = StoppableReader::new(&b"replacement"[..], cancel);
        let result = write_recovered_file(&mut reader, &destination);

        assert!(result.is_err());
        assert_eq!(std::fs::read(&destination).unwrap(), b"original");
        assert_eq!(std::fs::read_dir(&directory).unwrap().count(), 1);
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn successful_file_recovery_atomically_replaces_the_destination() {
        let directory = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-successful-file-recovery-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&directory).unwrap();
        let destination = directory.join("document.txt");
        std::fs::write(&destination, b"original").unwrap();

        write_recovered_file(&mut &b"recovered"[..], &destination).unwrap();

        assert_eq!(std::fs::read(&destination).unwrap(), b"recovered");
        assert_eq!(std::fs::read_dir(&directory).unwrap().count(), 1);
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn replace_target_guard_rejects_symlinks_and_directories() {
        let directory = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-replace-guard-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&directory).unwrap();
        let regular = directory.join("notes.md");
        std::fs::write(&regular, b"live").unwrap();
        let link = directory.join("link.md");
        std::os::unix::fs::symlink(&regular, &link).unwrap();

        assert!(ensure_safe_replace_target(&regular).is_ok());
        assert!(ensure_safe_replace_target(&directory.join("missing.md")).is_ok());
        assert!(ensure_safe_replace_target(&link).is_err());
        assert!(ensure_safe_replace_target(&directory).is_err());

        std::fs::remove_dir_all(directory).unwrap();
    }
}
