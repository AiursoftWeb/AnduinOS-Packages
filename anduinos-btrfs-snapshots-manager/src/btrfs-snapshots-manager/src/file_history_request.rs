use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

use anyhow::{Context, Result, bail, ensure};
use gio::prelude::*;

/// Top-level or subvolume mount paths that never belong to the `@root` system
/// snapshot stream even when running inside a single-mount test container.
const EXCLUDED_SYSTEM_PREFIXES: [&str; 17] = [
    "/home",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/tmp",
    "/.snapshots",
    "/mnt",
    "/media",
    "/lost+found",
    "/cdrom",
    "/var/tmp",
    "/var/run",
    "/var/log",
    "/var/lib/containers",
    "/var/lib/libvirt",
    "/boot/efi",
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HistoryScope {
    Home,
    System,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HistoryTargetKind {
    File,
    Directory,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HistoryTarget {
    pub scope: HistoryScope,
    pub relative_path: String,
    pub kind: HistoryTargetKind,
}

/// Turn a request from the unprivileged Nautilus extension into the only path
/// representations accepted by the history UI:
/// - `selection` / `folder`: a normalized path below the current user's real `/home/<user>` directory
/// - `system-selection` / `system-folder`: a normalized local `@root` path on the root filesystem
pub fn resolve_history_request(mode: &str, uri: &str) -> Result<HistoryTarget> {
    match mode {
        "selection" | "folder" => {
            let home =
                dirs::home_dir().context("The current user's home directory is unavailable")?;
            let canonical_home = home
                .canonicalize()
                .context("Could not resolve the current user's home directory")?;
            ensure!(
                canonical_home.parent() == Some(Path::new("/home")),
                "File History is available only for standard /home user directories"
            );
            resolve_history_request_in_home(mode, uri, &home)
        }
        "system-selection" | "system-folder" => {
            resolve_system_history_request_in_root(mode, uri, Path::new("/"), None)
        }
        _ => bail!("Unsupported file-history request"),
    }
}

fn resolve_history_request_in_home(mode: &str, uri: &str, home: &Path) -> Result<HistoryTarget> {
    ensure!(
        matches!(mode, "selection" | "folder"),
        "Unsupported file-history request"
    );

    let requested = extract_local_absolute_path(uri)?;
    let canonical_home = home
        .canonicalize()
        .context("Could not resolve the current user's home directory")?;
    let canonical_target = requested
        .canonicalize()
        .context("The selected file or folder no longer exists")?;

    // Reject symlinks anywhere in the caller-provided path. Canonicalizing for
    // containment alone would otherwise silently change which @home path the
    // user asked to inspect.
    let symlink_meta = std::fs::symlink_metadata(&requested)
        .context("Could not inspect the selected file or folder")?;
    ensure!(
        !symlink_meta.file_type().is_symlink() && canonical_target == requested,
        "Symbolic-link paths are not supported by File History"
    );
    ensure!(
        canonical_target.starts_with(&canonical_home),
        "Only files in the current user's home directory are supported"
    );

    let kind = classify_supported_kind(&symlink_meta)?;
    ensure!(
        mode != "folder" || kind == HistoryTargetKind::Directory,
        "The folder-history request does not refer to a folder"
    );

    let relative = canonical_target
        .strip_prefix(&canonical_home)
        .context("The selected path is outside the current user's home directory")?;
    let relative_path = utf8_normal_relative_path(relative)?;
    Ok(HistoryTarget {
        scope: HistoryScope::Home,
        relative_path,
        kind,
    })
}

fn resolve_system_history_request_in_root(
    mode: &str,
    uri: &str,
    root: &Path,
    expected_root_dev: Option<u64>,
) -> Result<HistoryTarget> {
    ensure!(
        matches!(mode, "system-selection" | "system-folder"),
        "Unsupported system file-history request"
    );

    let requested = extract_local_absolute_path(uri)?;
    let canonical_root = root
        .canonicalize()
        .context("Could not resolve the local system root")?;
    let root_dev = match expected_root_dev {
        Some(dev) => dev,
        None => std::fs::symlink_metadata(&canonical_root)
            .context("Could not inspect the local system root")?
            .dev(),
    };

    let symlink_meta = std::fs::symlink_metadata(&requested)
        .context("Could not inspect the selected system file or folder")?;
    let canonical_target = requested
        .canonicalize()
        .context("The selected system file or folder no longer exists")?;
    ensure!(
        !symlink_meta.file_type().is_symlink() && canonical_target == requested,
        "Symbolic-link paths are not supported by System File History"
    );
    ensure!(
        canonical_target.starts_with(&canonical_root) && canonical_target != canonical_root,
        "The selected path is outside the local system root"
    );
    ensure!(
        symlink_meta.dev() == root_dev,
        "Only paths on the local @root filesystem are supported by System File History"
    );

    let relative = canonical_target
        .strip_prefix(&canonical_root)
        .context("The selected path is outside the local system root")?;
    let relative_path = utf8_normal_relative_path(relative)?;
    ensure!(
        !relative_path.is_empty(),
        "System File History requires a specific path below /"
    );
    let logical_absolute = format!("/{relative_path}");
    ensure!(
        !is_excluded_system_path(&logical_absolute),
        "This system path is not part of the @root snapshot stream"
    );

    let kind = classify_supported_kind(&symlink_meta)?;
    ensure!(
        mode != "system-folder" || kind == HistoryTargetKind::Directory,
        "The system folder-history request does not refer to a folder"
    );

    Ok(HistoryTarget {
        scope: HistoryScope::System,
        relative_path,
        kind,
    })
}

pub fn is_excluded_system_path(absolute_path: &str) -> bool {
    if absolute_path == "/" {
        return true;
    }
    EXCLUDED_SYSTEM_PREFIXES.iter().any(|prefix| {
        absolute_path == *prefix
            || absolute_path
                .strip_prefix(prefix)
                .is_some_and(|rest| rest.starts_with('/'))
    })
}

fn extract_local_absolute_path(uri: &str) -> Result<PathBuf> {
    let file = gio::File::for_uri(uri);
    ensure!(
        file.uri_scheme().as_deref() == Some("file"),
        "Only local files can be opened in File History"
    );
    let requested = file
        .path()
        .context("The file-history request has no local path")?;
    ensure!(requested.is_absolute(), "The selected path is not absolute");
    Ok(requested)
}

fn classify_supported_kind(metadata: &std::fs::Metadata) -> Result<HistoryTargetKind> {
    if metadata.is_dir() {
        Ok(HistoryTargetKind::Directory)
    } else if metadata.is_file() {
        Ok(HistoryTargetKind::File)
    } else {
        bail!("Only regular files and folders are supported");
    }
}

fn utf8_normal_relative_path(path: &Path) -> Result<String> {
    let mut normalized = PathBuf::new();
    for component in path.components() {
        match component {
            Component::Normal(value) => normalized.push(value),
            _ => bail!("The selected path is not a normalized path"),
        }
    }
    normalized
        .to_str()
        .map(ToOwned::to_owned)
        .context("The selected path is not valid UTF-8")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-nautilus-request-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir_all(root.join("Documents/Reports")).unwrap();
        std::fs::write(root.join("Documents/report.txt"), b"history").unwrap();
        root
    }

    fn system_fixture() -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-system-request-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir_all(root.join("etc/apt")).unwrap();
        std::fs::create_dir_all(root.join("var/log")).unwrap();
        std::fs::create_dir_all(root.join("tmp")).unwrap();
        std::fs::create_dir_all(root.join("home/alice")).unwrap();
        std::fs::write(root.join("etc/fstab"), b"UUID=test / btrfs subvol=@root 0 0\n").unwrap();
        std::fs::write(root.join("var/log/syslog"), b"log\n").unwrap();
        std::fs::write(root.join("tmp/scratch"), b"tmp\n").unwrap();
        std::fs::write(root.join("home/alice/notes.txt"), b"home\n").unwrap();
        root
    }

    fn uri(path: &Path) -> String {
        gio::File::for_path(path).uri().to_string()
    }

    #[test]
    fn selection_becomes_a_home_relative_file_target() {
        let home = fixture();
        let target = resolve_history_request_in_home(
            "selection",
            &uri(&home.join("Documents/report.txt")),
            &home,
        )
        .unwrap();
        assert_eq!(target.scope, HistoryScope::Home);
        assert_eq!(target.relative_path, "Documents/report.txt");
        assert_eq!(target.kind, HistoryTargetKind::File);
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn background_request_accepts_a_local_home_folder() {
        let home = fixture();
        let target =
            resolve_history_request_in_home("folder", &uri(&home.join("Documents/Reports")), &home)
                .unwrap();
        assert_eq!(target.scope, HistoryScope::Home);
        assert_eq!(target.relative_path, "Documents/Reports");
        assert_eq!(target.kind, HistoryTargetKind::Directory);
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn folder_request_rejects_a_file() {
        let home = fixture();
        let result = resolve_history_request_in_home(
            "folder",
            &uri(&home.join("Documents/report.txt")),
            &home,
        );
        assert!(result.is_err());
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn request_rejects_paths_outside_home() {
        let home = fixture();
        let outside = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-nautilus-outside-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::write(&outside, b"outside").unwrap();
        assert!(resolve_history_request_in_home("selection", &uri(&outside), &home).is_err());
        std::fs::remove_file(outside).unwrap();
        std::fs::remove_dir_all(home).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn request_rejects_a_symlink_even_when_it_points_inside_home() {
        use std::os::unix::fs::symlink;

        let home = fixture();
        symlink(
            home.join("Documents/report.txt"),
            home.join("Documents/report-link.txt"),
        )
        .unwrap();
        assert!(
            resolve_history_request_in_home(
                "selection",
                &uri(&home.join("Documents/report-link.txt")),
                &home,
            )
            .is_err()
        );
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn system_request_accepts_regular_root_file_and_directory() {
        let root = system_fixture();
        let file_target = resolve_system_history_request_in_root(
            "system-selection",
            &uri(&root.join("etc/fstab")),
            &root,
            None,
        )
        .unwrap();
        assert_eq!(file_target.scope, HistoryScope::System);
        assert_eq!(file_target.relative_path, "etc/fstab");
        assert_eq!(file_target.kind, HistoryTargetKind::File);

        let dir_target = resolve_system_history_request_in_root(
            "system-folder",
            &uri(&root.join("etc/apt")),
            &root,
            None,
        )
        .unwrap();
        assert_eq!(dir_target.scope, HistoryScope::System);
        assert_eq!(dir_target.relative_path, "etc/apt");
        assert_eq!(dir_target.kind, HistoryTargetKind::Directory);

        // system-folder must reject regular files
        assert!(
            resolve_system_history_request_in_root(
                "system-folder",
                &uri(&root.join("etc/fstab")),
                &root,
                None,
            )
            .is_err()
        );
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn system_request_rejects_excluded_prefixes_different_mount_and_symlinks() {
        use std::os::unix::fs::symlink;

        let root = system_fixture();
        // Excluded virtual / separate subvolume prefixes
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&root.join("var/log/syslog")),
                &root,
                None,
            )
            .is_err()
        );
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&root.join("tmp/scratch")),
                &root,
                None,
            )
            .is_err()
        );
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&root.join("home/alice/notes.txt")),
                &root,
                None,
            )
            .is_err()
        );
        // Root directory itself is rejected
        assert!(
            resolve_system_history_request_in_root("system-folder", &uri(&root), &root, None)
                .is_err()
        );
        // Different st_dev mount point is rejected
        let actual_dev = std::fs::symlink_metadata(root.join("etc/fstab"))
            .unwrap()
            .dev();
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&root.join("etc/fstab")),
                &root,
                Some(actual_dev.wrapping_add(1)),
            )
            .is_err()
        );
        // Symlink inside @root is rejected
        symlink(root.join("etc/fstab"), root.join("etc/fstab.link")).unwrap();
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&root.join("etc/fstab.link")),
                &root,
                None,
            )
            .is_err()
        );
        // Non-regular FIFO is rejected
        let fifo = root.join("etc/test.fifo");
        let c_fifo = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(c_fifo.as_ptr(), 0o600) }, 0);
        assert!(
            resolve_system_history_request_in_root(
                "system-selection",
                &uri(&fifo),
                &root,
                None,
            )
            .is_err()
        );

        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn excluded_system_prefix_filter_respects_path_boundaries() {
        assert!(is_excluded_system_path("/"));
        assert!(is_excluded_system_path("/proc"));
        assert!(is_excluded_system_path("/proc/cpuinfo"));
        assert!(is_excluded_system_path("/sys/class/net"));
        assert!(is_excluded_system_path("/dev/null"));
        assert!(is_excluded_system_path("/tmp/foo"));
        assert!(is_excluded_system_path("/.snapshots/foo"));
        assert!(is_excluded_system_path("/var/log/apt/history.log"));
        assert!(is_excluded_system_path("/boot/efi/EFI"));
        // Paths sharing a string prefix without a path boundary must NOT be excluded
        assert!(!is_excluded_system_path("/etc/fstab"));
        assert!(!is_excluded_system_path("/usr/share/doc/readme"));
        assert!(!is_excluded_system_path("/var/lib/dpkg/status"));
        assert!(!is_excluded_system_path("/homedir-config"));
        assert!(!is_excluded_system_path("/tmpfiles-custom"));
    }
}
