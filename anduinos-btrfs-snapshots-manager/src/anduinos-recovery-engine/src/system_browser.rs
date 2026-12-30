use std::fs::{File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use crate::browse_lock::{DeploymentBrowseLock, acquire_shared_deployment_lock_at};
use crate::model::DeploymentId;
use crate::personal::{
    PersonalDirectoryEntry, duplicate_file, list_directory_fd, open_beneath,
    open_beneath_allow_final_mount, validate_relative_path,
};

pub struct SystemSnapshotBrowser {
    root: File,
    _lease: DeploymentBrowseLock,
}

impl SystemSnapshotBrowser {
    pub fn open(
        store_root: &Path,
        id: DeploymentId,
    ) -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        let lease = acquire_shared_deployment_lock_at(store_root, &id.to_string())?;
        let store = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_CLOEXEC | libc::O_DIRECTORY | libc::O_NOFOLLOW)
            .open(store_root)?;
        let relative = Path::new("deployments").join(id.to_string());
        let container = open_beneath(
            store.as_raw_fd(),
            &relative,
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC,
        )?;
        // `root` is the one intentional Btrfs subvolume boundary. Resolve its
        // fixed name from the trusted deployment container, then prohibit any
        // further filesystem crossing while browsing snapshot contents.
        let root = open_beneath_allow_final_mount(
            container.as_raw_fd(),
            Path::new("root"),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC,
        )?;
        Ok(Self {
            root,
            _lease: lease,
        })
    }

    pub fn list(
        &self,
        relative_path: &str,
    ) -> Result<Vec<PersonalDirectoryEntry>, Box<dyn std::error::Error + Send + Sync>> {
        validate_relative_path(relative_path, true)?;
        let directory = if relative_path.is_empty() {
            duplicate_file(&self.root)?
        } else {
            open_beneath(
                self.root.as_raw_fd(),
                Path::new(relative_path),
                libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC,
            )?
        };
        Ok(list_directory_fd(directory.as_raw_fd())?)
    }

    pub fn open_file(
        &self,
        relative_path: &str,
    ) -> Result<File, Box<dyn std::error::Error + Send + Sync>> {
        validate_relative_path(relative_path, false)?;
        // Open with O_NONBLOCK so a FIFO inside a snapshot cannot block the
        // privileged helper before the regular-file check runs.
        let file = open_beneath(
            self.root.as_raw_fd(),
            Path::new(relative_path),
            libc::O_RDONLY | libc::O_CLOEXEC | libc::O_NONBLOCK,
        )?;
        if !file.metadata()?.file_type().is_file() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "Only regular files can be exported",
            )
            .into());
        }
        clear_nonblock(&file)?;
        Ok(file)
    }
}

pub(crate) fn clear_nonblock(file: &File) -> std::io::Result<()> {
    let flags = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETFL) };
    if flags < 0 {
        return Err(std::io::Error::last_os_error());
    }
    if (flags & libc::O_NONBLOCK) != 0
        && unsafe { libc::fcntl(file.as_raw_fd(), libc::F_SETFL, flags & !libc::O_NONBLOCK) } < 0
    {
        return Err(std::io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::personal::PersonalEntryKind;
    use std::io::Read;
    use std::os::unix::fs::symlink;
    use std::path::PathBuf;

    struct StoreFixture {
        store: PathBuf,
        id: DeploymentId,
    }

    impl StoreFixture {
        fn new(label: &str) -> Self {
            let store = std::env::temp_dir().join(format!(
                "anduinos-system-browser-test-{label}-{}",
                uuid::Uuid::new_v4()
            ));
            let id = DeploymentId::new();
            let root = store.join("deployments").join(id.to_string()).join("root");
            std::fs::create_dir_all(root.join("etc/apt")).unwrap();
            std::fs::write(root.join("etc/fstab"), b"UUID=test / btrfs subvol=@root 0 0\n")
                .unwrap();
            std::fs::write(root.join("etc/apt/sources.list"), b"deb https://example.test\n")
                .unwrap();
            Self { store, id }
        }

        fn root(&self) -> PathBuf {
            self.store
                .join("deployments")
                .join(self.id.to_string())
                .join("root")
        }
    }

    impl Drop for StoreFixture {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.store);
        }
    }

    #[test]
    fn lists_and_opens_regular_files_beneath_deployment_root() {
        let fixture = StoreFixture::new("regular");
        let browser = SystemSnapshotBrowser::open(&fixture.store, fixture.id).unwrap();

        let entries = browser.list("etc").unwrap();
        assert!(
            entries
                .iter()
                .any(|entry| entry.name == "fstab" && entry.kind == PersonalEntryKind::File)
        );
        assert!(
            entries
                .iter()
                .any(|entry| entry.name == "apt" && entry.kind == PersonalEntryKind::Directory)
        );

        let mut file = browser.open_file("etc/fstab").unwrap();
        let mut contents = String::new();
        file.read_to_string(&mut contents).unwrap();
        assert_eq!(contents, "UUID=test / btrfs subvol=@root 0 0\n");

        let flags = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETFL) };
        assert_eq!(flags & libc::O_NONBLOCK, 0);
    }

    #[test]
    fn rejects_symlink_file_and_symlink_parent_inside_snapshot() {
        let fixture = StoreFixture::new("symlink");
        symlink("/etc/passwd", fixture.root().join("etc/link-out")).unwrap();
        symlink("etc/fstab", fixture.root().join("etc/link-in")).unwrap();
        symlink("apt", fixture.root().join("etc/apt-link")).unwrap();

        let browser = SystemSnapshotBrowser::open(&fixture.store, fixture.id).unwrap();
        assert!(browser.open_file("etc/link-out").is_err());
        assert!(browser.open_file("etc/link-in").is_err());
        assert!(browser.list("etc/apt-link").is_err());
        assert!(browser.open_file("etc/apt-link/sources.list").is_err());
    }

    #[test]
    fn rejects_traversal_absolute_nul_and_control_bytes() {
        let fixture = StoreFixture::new("paths");
        let browser = SystemSnapshotBrowser::open(&fixture.store, fixture.id).unwrap();

        for unsafe_path in [
            "/etc/fstab",
            "../root/etc/fstab",
            "etc/../../etc/fstab",
            "etc/fstab\0",
            "etc/bad\nname",
            "",
        ] {
            assert!(
                browser.open_file(unsafe_path).is_err(),
                "expected open_file to reject {unsafe_path:?}"
            );
        }
        for unsafe_dir in ["/etc", "..", "etc/../etc", "etc\0", "etc/\x07"] {
            assert!(
                browser.list(unsafe_dir).is_err(),
                "expected list to reject {unsafe_dir:?}"
            );
        }
    }

    #[test]
    fn rejects_fifo_without_blocking() {
        let fixture = StoreFixture::new("fifo");
        let fifo = fixture.root().join("etc/blocking.fifo");
        let c_path = std::ffi::CString::new(fifo.to_str().unwrap()).unwrap();
        let rc = unsafe { libc::mkfifo(c_path.as_ptr(), 0o600) };
        assert_eq!(rc, 0, "mkfifo failed: {}", std::io::Error::last_os_error());

        let browser = SystemSnapshotBrowser::open(&fixture.store, fixture.id).unwrap();
        let started = std::time::Instant::now();
        let result = browser.open_file("etc/blocking.fifo");
        assert!(result.is_err());
        assert!(
            started.elapsed() < std::time::Duration::from_secs(2),
            "FIFO open must not block"
        );
    }

    #[test]
    fn rejects_directory_as_export_file() {
        let fixture = StoreFixture::new("dir");
        let browser = SystemSnapshotBrowser::open(&fixture.store, fixture.id).unwrap();
        assert!(browser.open_file("etc").is_err());
    }
}
