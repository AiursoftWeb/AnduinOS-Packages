use std::ffi::OsStr;
use std::fmt;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

use sha2::{Digest, Sha256};

use crate::RECOVERY_STORE_ROOT;
use crate::model::DeploymentRecord;
#[cfg(test)]
use crate::model::DeploymentState;
use crate::store::DeploymentStore;
use crate::transaction::{
    CONTINUE_BOOT_PROTOCOL_VERSION, RECOVERY_PROTOCOL_VERSION, RollbackPhase, TransactionStore,
};

const GRUB_PROBE: &str = "/usr/sbin/grub-probe";
const MACHINE_KEY: &str = "/etc/anduinos-luks/machine.key";
const GRUB_MKRELPATH: &str = "/usr/bin/grub-mkrelpath";
const GRUB_EDITENV: &str = "/usr/bin/grub-editenv";
const MOUNTPOINT: &str = "/usr/bin/mountpoint";
const LSINITRD: &str = "/usr/bin/lsinitrd";
const KERNEL_RELEASE: &str = "/proc/sys/kernel/osrelease";
const SYSTEM_BOOT_ROOT: &str = "/boot";
const RECOVERY_BOOT_DIRECTORY: &str = "recovery-boot";
const RECOVERY_KERNEL: &str = "vmlinuz";
const RECOVERY_INITRAMFS: &str = "initrd.img";
pub const RECOVERY_CONFIRM: &str = "confirm";
const SYSTEM_CONFIRM_BINARY: &str = "/usr/libexec/anduinos-btrfs-snapshots-manager-confirm";
const INITRAMFS_SCRIPT: &str =
    "var/lib/dracut/hooks/pre-mount/50-anduinos-btrfs-snapshots-manager.sh";
const INITRAMFS_BINARY: &str = "usr/libexec/anduinos-btrfs-snapshots-manager-initramfs";
const INITRAMFS_CONFIRM_BINARY: &str = "usr/libexec/anduinos-btrfs-snapshots-manager-confirm";
const INITRAMFS_PROTOCOL: &str = "etc/anduinos-btrfs-snapshots-manager/recovery-protocol-version";
const INITRAMFS_REQUIRED_TOOLS: [&str; 7] = [
    "usr/bin/cat",
    "usr/bin/chmod",
    "usr/bin/cp",
    "usr/bin/ln",
    "usr/bin/mkdir",
    "usr/bin/sync",
    "usr/sbin/reboot",
];
/// Default path for the external GRUB environment block on the ESP.
///
/// WARNING (FAT32 / vfat ESP case-sensitivity):
/// The AnduinOS installer creates `/boot/efi/EFI/AnduinOS` (mixed case), while
/// some older installations have `/boot/efi/EFI/anduinos` (lowercase). On Linux
/// `vfat` mounts with `utf8`/`shortname=mixed`, `stat("/boot/efi/EFI/anduinos")`
/// can return `ENOENT` while `mkdir` still fails with `EEXIST` against
/// `EFI/AnduinOS` (GitHub Discussion #492). Runtime code MUST use
/// [`resolve_grub_external_environment`] / [`resolve_esp_anduinos_dir`] rather
/// than assuming lowercase `EFI/anduinos`.
pub const GRUB_EXTERNAL_ENVIRONMENT: &str =
    "/boot/efi/EFI/anduinos/btrfs-snapshots-manager-grubenv";
pub const GRUB_EXTERNAL_ENVIRONMENT_FILENAME: &str = "btrfs-snapshots-manager-grubenv";
pub const GRUB_NEXT_ENTRY_VARIABLE: &str = "btrfs_snapshots_manager_next_entry";

/// Resolve the existing `AnduinOS` / `anduinos` directory under `efi_directory`
/// (`/boot/efi/EFI`) case-insensitively, falling back to `efi_directory/anduinos`
/// when no matching directory exists yet.
pub fn resolve_esp_anduinos_dir(efi_directory: &Path) -> PathBuf {
    if let Ok(entries) = fs::read_dir(efi_directory) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            if name
                .to_str()
                .is_some_and(|s| s.eq_ignore_ascii_case("anduinos"))
                && entry.file_type().is_ok_and(|t| t.is_dir())
            {
                return entry.path();
            }
        }
    }
    efi_directory.join("anduinos")
}

/// Resolve the live external GRUB environment block path on `/boot/efi/EFI`,
/// reusing an existing `EFI/AnduinOS` or `EFI/anduinos` directory.
pub fn resolve_grub_external_environment() -> PathBuf {
    resolve_esp_anduinos_dir(Path::new("/boot/efi/EFI")).join(GRUB_EXTERNAL_ENVIRONMENT_FILENAME)
}
const MAX_TOOL_OUTPUT: usize = 4096;
const MAX_INITRAMFS_LISTING: usize = 16 * 1024 * 1024;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BootErrorCode {
    NoTransaction,
    InvalidTransaction,
    InvalidDeployment,
    UnsupportedEnvironment,
    UnsafeOutput,
    CommandFailed,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RecoveryBootArtifacts {
    pub kernel_release: String,
    pub kernel_sha256: String,
    pub initramfs_sha256: String,
    pub confirm_sha256: String,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct BootError {
    pub code: BootErrorCode,
    pub message: String,
}

impl BootError {
    fn new(code: BootErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}

impl fmt::Display for BootError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.message.fmt(formatter)
    }
}

impl std::error::Error for BootError {}

pub trait BootToolRunner: Clone + Send + Sync + 'static {
    fn output(&self, program: &Path, arguments: &[&OsStr]) -> Result<String, BootError>;
}

#[derive(Clone, Copy, Debug, Default)]
pub struct SystemBootToolRunner;

impl BootToolRunner for SystemBootToolRunner {
    fn output(&self, program: &Path, arguments: &[&OsStr]) -> Result<String, BootError> {
        let output = Command::new(program)
            .args(arguments)
            .env_clear()
            .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
            .env("LC_ALL", "C")
            .output()
            .map_err(|error| {
                BootError::new(
                    BootErrorCode::CommandFailed,
                    format!("Could not execute {}: {error}", program.display()),
                )
            })?;
        if !output.status.success() {
            return Err(BootError::new(
                BootErrorCode::CommandFailed,
                format!("{} exited with {}", program.display(), output.status),
            ));
        }
        let maximum_output = if program == Path::new(LSINITRD) {
            MAX_INITRAMFS_LISTING
        } else {
            MAX_TOOL_OUTPUT
        };
        if output.stdout.len() > maximum_output {
            return Err(BootError::new(
                BootErrorCode::UnsafeOutput,
                format!("{} returned excessive output", program.display()),
            ));
        }
        String::from_utf8(output.stdout).map_err(|_| {
            BootError::new(
                BootErrorCode::UnsafeOutput,
                format!("{} returned non-UTF-8 output", program.display()),
            )
        })
    }
}

#[derive(Clone, Debug)]
pub struct BootIntegration<R = SystemBootToolRunner> {
    snapshot_root: PathBuf,
    runner: R,
}

impl Default for BootIntegration<SystemBootToolRunner> {
    fn default() -> Self {
        Self::new(RECOVERY_STORE_ROOT, SystemBootToolRunner)
    }
}

impl BootIntegration<SystemBootToolRunner> {
    /// Provision the external GRUB environment at runtime as well as from the
    /// package maintainer script. ISO installations copy an already configured
    /// root filesystem, so their target ESP was not mounted when postinst ran.
    pub fn ensure_external_environment_block(&self) -> Result<String, BootError> {
        let efi_root = Path::new("/boot/efi");
        self.runner.output(
            Path::new(MOUNTPOINT),
            &[OsStr::new("-q"), efi_root.as_os_str()],
        )?;
        ensure_real_directory(efi_root, false)?;

        let efi_directory = efi_root.join("EFI");
        ensure_real_directory(&efi_directory, true)?;
        let anduinos_directory = resolve_esp_anduinos_dir(&efi_directory);
        ensure_real_directory(&anduinos_directory, true)?;

        let environment = anduinos_directory.join(GRUB_EXTERNAL_ENVIRONMENT_FILENAME);
        let environment = environment.as_path();
        match fs::symlink_metadata(environment) {
            Ok(_) => validate_environment_file(environment)?,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                self.runner.output(
                    Path::new(GRUB_EDITENV),
                    &[environment.as_os_str(), OsStr::new("create")],
                )?;
                validate_environment_file(environment)?;
            }
            Err(error) => {
                return Err(BootError::new(
                    BootErrorCode::UnsupportedEnvironment,
                    format!("Could not inspect {}: {error}", environment.display()),
                ));
            }
        }
        protect_environment_file(environment)?;
        self.verify_external_environment_block()
    }

    pub fn provision_recovery_boot_artifacts(&self) -> Result<RecoveryBootArtifacts, BootError> {
        self.provision_recovery_boot_artifacts_from(
            Path::new(KERNEL_RELEASE),
            Path::new(SYSTEM_BOOT_ROOT),
            Path::new(SYSTEM_CONFIRM_BINARY),
        )
    }

    /// Verify that the running kernel, initramfs, userspace confirmation
    /// engine, and snapshot-external executable storage can support recovery.
    pub fn verify_recovery_boot_source(&self) -> Result<(), BootError> {
        self.verify_recovery_boot_source_from(
            Path::new(KERNEL_RELEASE),
            Path::new(SYSTEM_BOOT_ROOT),
            Path::new(SYSTEM_CONFIRM_BINARY),
        )?;
        ensure_real_directory(&self.snapshot_root, false)?;
        ensure_executable_filesystem(&self.snapshot_root)
    }
}

impl<R: BootToolRunner> BootIntegration<R> {
    /// Old initrds cannot acknowledge the deliberate extra boot. Keep their
    /// same-kernel path; a cross-kernel legacy target needs offline recovery.
    pub fn target_recovery_protocol(&self, target: &DeploymentRecord) -> Result<u32, BootError> {
        let release = self.target_kernel_release(target)?;
        let image = self
            .snapshot_root
            .join("deployments")
            .join(target.id.to_string())
            .join("root/boot")
            .join(format!("initrd.img-{release}"));
        ensure_regular_file(&image)?;
        let value = self.runner.output(
            Path::new(LSINITRD),
            &[
                OsStr::new("--file"),
                OsStr::new(INITRAMFS_PROTOCOL),
                image.as_os_str(),
            ],
        )?;
        match value.trim().parse::<u32>().ok() {
            Some(RECOVERY_PROTOCOL_VERSION) => Ok(RECOVERY_PROTOCOL_VERSION),
            Some(CONTINUE_BOOT_PROTOCOL_VERSION)
                if read_kernel_release(Path::new(KERNEL_RELEASE))? == release =>
            {
                Ok(CONTINUE_BOOT_PROTOCOL_VERSION)
            }
            _ => Err(BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                "This older snapshot requires offline recovery. Use Live Rescue Center or the independent Recovery Environment.",
            )),
        }
    }

    pub fn target_kernel_release(&self, target: &DeploymentRecord) -> Result<String, BootError> {
        // Manual snapshots can be taken after installing a new kernel but before
        // rebooting. The recorded running ABI is not necessarily GRUB's default.
        let root = self
            .snapshot_root
            .join("deployments")
            .join(target.id.to_string())
            .join("root");
        crate::operations::read_default_installed_kernel_release(&root)
            .map_err(|error| BootError::new(BootErrorCode::InvalidDeployment, error.message))
    }

    fn verify_recovery_boot_source_from(
        &self,
        kernel_release_path: &Path,
        system_boot: &Path,
        confirm_binary: &Path,
    ) -> Result<(String, PathBuf, PathBuf), BootError> {
        let kernel_release = read_kernel_release(kernel_release_path)?;
        let kernel = system_boot.join(format!("vmlinuz-{kernel_release}"));
        let initramfs = system_boot.join(format!("initrd.img-{kernel_release}"));
        ensure_regular_file(&kernel)?;
        ensure_regular_file(&initramfs)?;
        ensure_regular_file(confirm_binary)?;
        self.verify_initramfs_compatibility(&initramfs)?;
        Ok((kernel_release, kernel, initramfs))
    }

    fn provision_recovery_boot_artifacts_from(
        &self,
        kernel_release_path: &Path,
        system_boot: &Path,
        confirm_binary: &Path,
    ) -> Result<RecoveryBootArtifacts, BootError> {
        let (kernel_release, kernel, initramfs) = self.verify_recovery_boot_source_from(
            kernel_release_path,
            system_boot,
            confirm_binary,
        )?;

        ensure_real_directory(&self.snapshot_root, false)?;
        let recovery_boot = self.snapshot_root.join(RECOVERY_BOOT_DIRECTORY);
        ensure_real_directory(&recovery_boot, true)?;
        ensure_executable_filesystem(&recovery_boot)?;
        copy_regular_file_atomic(&kernel, &recovery_boot.join(RECOVERY_KERNEL), 0o600)?;
        copy_regular_file_atomic(&initramfs, &recovery_boot.join(RECOVERY_INITRAMFS), 0o600)?;
        copy_regular_file_atomic(confirm_binary, &recovery_boot.join(RECOVERY_CONFIRM), 0o700)?;
        ensure_protected_executable(&recovery_boot.join(RECOVERY_CONFIRM))?;

        Ok(RecoveryBootArtifacts {
            kernel_release,
            kernel_sha256: hash_regular_file(&recovery_boot.join(RECOVERY_KERNEL))?,
            initramfs_sha256: hash_regular_file(&recovery_boot.join(RECOVERY_INITRAMFS))?,
            confirm_sha256: hash_regular_file(&recovery_boot.join(RECOVERY_CONFIRM))?,
        })
    }

    fn verify_initramfs_compatibility(&self, initramfs: &Path) -> Result<(), BootError> {
        let output = self
            .runner
            .output(Path::new(LSINITRD), &[initramfs.as_os_str()])?;
        for required in [
            INITRAMFS_SCRIPT,
            INITRAMFS_BINARY,
            INITRAMFS_CONFIRM_BINARY,
            INITRAMFS_PROTOCOL,
        ]
        .into_iter()
        .chain(INITRAMFS_REQUIRED_TOOLS)
        {
            if !initramfs_listing_contains(&output, required) {
                return Err(BootError::new(
                    BootErrorCode::UnsupportedEnvironment,
                    format!(
                        "The current initramfs does not contain recovery protocol {RECOVERY_PROTOCOL_VERSION}: missing {required}"
                    ),
                ));
            }
        }
        let protocol = self.runner.output(
            Path::new(LSINITRD),
            &[
                OsStr::new("--file"),
                OsStr::new(INITRAMFS_PROTOCOL),
                initramfs.as_os_str(),
            ],
        )?;
        if protocol.trim() != RECOVERY_PROTOCOL_VERSION.to_string() {
            return Err(BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                "The current initramfs must be refreshed before preparing a restore",
            ));
        }
        Ok(())
    }

    pub fn new(snapshot_root: impl Into<PathBuf>, runner: R) -> Self {
        Self {
            snapshot_root: snapshot_root.into(),
            runner,
        }
    }

    pub fn verify_external_environment_block(&self) -> Result<String, BootError> {
        let env_path = resolve_grub_external_environment();
        let output = self.runner.output(
            Path::new(GRUB_EDITENV),
            &[env_path.as_os_str(), OsStr::new("list")],
        )?;
        if output.lines().any(|line| {
            line.len() > 1024
                || line.chars().any(|character| character.is_control())
                || !line.contains('=')
        }) {
            return Err(BootError::new(
                BootErrorCode::UnsafeOutput,
                "GRUB returned unsafe external environment data",
            ));
        }
        Ok(env_path.to_string_lossy().into_owned())
    }

    pub fn recovery_menu_entry(&self) -> Result<Option<String>, BootError> {
        self.recovery_menu_entry_with_key(None)
    }

    /// The rollback entry bypasses Ubuntu's 10_linux generator, so it must
    /// explicitly use the same encrypted-root RAM handoff as normal boots.
    /// Only the installer's exported opt-in selects this path. The credential
    /// stays inside the encrypted root and is read by GRUB into RAM at boot;
    /// neither the ESP nor the stored recovery initramfs receives its bytes.
    pub fn encrypted_recovery_menu_entry(&self) -> Result<Option<String>, BootError> {
        let abstraction = self.runner.output(
            Path::new(GRUB_PROBE),
            &[OsStr::new("--target=abstraction"), OsStr::new("/")],
        )?;
        if !abstraction
            .split_whitespace()
            .any(|value| value == "cryptodisk")
        {
            return Err(BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                "Encrypted recovery handoff requires an encrypted root",
            ));
        }
        let key = Path::new(MACHINE_KEY);
        let metadata = fs::symlink_metadata(key).map_err(|error| {
            BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                format!("Could not inspect the internal boot credential: {error}"),
            )
        })?;
        validate_machine_credential(
            metadata.is_file(),
            metadata.uid(),
            metadata.mode(),
            metadata.len(),
        )?;
        let key_path = self.grub_path(key)?;
        if key_path != "/@root/etc/anduinos-luks/machine.key" {
            return Err(BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                "Encrypted recovery handoff requires the installed @root credential",
            ));
        }
        self.recovery_menu_entry_with_key(Some(&key_path))
    }

    fn recovery_menu_entry_with_key(
        &self,
        machine_key: Option<&str>,
    ) -> Result<Option<String>, BootError> {
        let Some(transaction) = TransactionStore::new(&self.snapshot_root)
            .load_pending()
            .map_err(|error| BootError::new(BootErrorCode::InvalidTransaction, error.message))?
        else {
            return Ok(None);
        };
        if !matches!(
            transaction.phase,
            RollbackPhase::Preparing | RollbackPhase::Armed
        ) {
            return Ok(None);
        }
        if !matches!(
            transaction.recovery_protocol_version,
            CONTINUE_BOOT_PROTOCOL_VERSION | RECOVERY_PROTOCOL_VERSION
        ) {
            return Err(BootError::new(
                BootErrorCode::InvalidTransaction,
                "A legacy recovery transaction cannot be armed with the current boot protocol",
            ));
        }
        let target = DeploymentStore::new(&self.snapshot_root)
            .load_record(transaction.target_deployment_id)
            .map_err(|error| BootError::new(BootErrorCode::InvalidDeployment, error.message))?;
        if !target.can_restore() {
            return Err(BootError::new(
                BootErrorCode::InvalidDeployment,
                "GRUB recovery target is not a complete, healthy snapshot",
            ));
        }
        let recovery_boot = self.snapshot_root.join(RECOVERY_BOOT_DIRECTORY);
        let kernel = recovery_boot.join(RECOVERY_KERNEL);
        let initramfs = recovery_boot.join(RECOVERY_INITRAMFS);
        let confirm = recovery_boot.join(RECOVERY_CONFIRM);
        ensure_regular_file(&kernel)?;
        ensure_regular_file(&initramfs)?;
        ensure_protected_executable(&confirm)?;
        ensure_executable_filesystem(&recovery_boot)?;
        verify_digest(
            &kernel,
            &transaction.recovery_kernel_sha256,
            "recovery kernel",
        )?;
        verify_digest(
            &initramfs,
            &transaction.recovery_initramfs_sha256,
            "recovery initramfs",
        )?;
        verify_digest(
            &confirm,
            &transaction.recovery_confirm_sha256,
            "recovery confirmation engine",
        )?;
        let kernel_path = self.grub_path(&kernel)?;
        let initramfs_path = self.grub_path(&initramfs)?;
        let id = transaction.id.to_string();
        let entry_id = &transaction.grub_entry_id;
        let fs_uuid = &transaction.root_filesystem_uuid;
        let handoff = machine_key.map_or_else(String::new, |path| {
            format!(" newc:/anduinos-unlock.key:{path}")
        });
        // Protocol 2 resumes in its recovery entry after an interrupted apply.
        // Protocol 3 must return to normal boot after the disk switch instead.
        // In particular, Home-only recovery keeps the current grub.cfg, so
        // rearming here would select this same entry on every restart forever.
        // An interrupted protocol-3 apply is safely reverted by the normal
        // initramfs hook; it does not need a second one-shot recovery selection.
        let retry_selection = if transaction.restarts_after_apply() {
            String::new()
        } else {
            format!(
                "\tset btrfs_snapshots_manager_next_entry='{entry_id}'\n\
                 \tsave_env -f \"($btrfs_snapshots_manager_esp)/EFI/anduinos/btrfs-snapshots-manager-grubenv\" btrfs_snapshots_manager_next_entry\n"
            )
        };
        Ok(Some(format!(
            "menuentry 'Start snapshot rollback (one-time)' --class anduinos --class gnu-linux --id '{entry_id}' {{\n\
             \tinsmod btrfs\n\
             \tsearch --no-floppy --fs-uuid --set=root {fs_uuid}\n\
             \techo 'Starting AnduinOS system recovery…'\n\
             {retry_selection}\tlinux {kernel_path} root=UUID={fs_uuid} ro rootflags=subvol=@root anduinos.btrfs_snapshots_manager={id} anduinos.btrfs_snapshots_manager_protocol={protocol}\n\
             \tinitrd {initramfs_path}{handoff}\n\
             }}\n",
            protocol = transaction.recovery_protocol_version
        )))
    }

    pub fn arm_pending_once(&self) -> Result<String, BootError> {
        self.verify_external_environment_block()?;
        let transaction = TransactionStore::new(&self.snapshot_root)
            .load_pending()
            .map_err(|error| BootError::new(BootErrorCode::InvalidTransaction, error.message))?
            .ok_or_else(|| {
                BootError::new(
                    BootErrorCode::NoTransaction,
                    "No rollback transaction is pending",
                )
            })?;
        if transaction.phase != RollbackPhase::Armed {
            return Err(BootError::new(
                BootErrorCode::InvalidTransaction,
                "Only an armed rollback transaction can select the one-shot GRUB entry",
            ));
        }
        if !matches!(
            transaction.recovery_protocol_version,
            CONTINUE_BOOT_PROTOCOL_VERSION | RECOVERY_PROTOCOL_VERSION
        ) {
            return Err(BootError::new(
                BootErrorCode::InvalidTransaction,
                "A legacy recovery transaction cannot be selected for boot",
            ));
        }
        let env_path = resolve_grub_external_environment();
        let selection = format!("{GRUB_NEXT_ENTRY_VARIABLE}={}", transaction.grub_entry_id);
        self.runner.output(
            Path::new(GRUB_EDITENV),
            &[
                env_path.as_os_str(),
                OsStr::new("set"),
                OsStr::new(&selection),
            ],
        )?;
        Ok(transaction.grub_entry_id)
    }

    /// Clear Disk Snapshots Manager's selector without treating an already-clear GRUB
    /// environment as an error. Cleanup runs before and after the selector is
    /// armed, and grub-editenv returns a failure for an absent variable.
    pub fn clear_pending_once(&self) -> Result<(), BootError> {
        let env_path = resolve_grub_external_environment();
        let output = self.runner.output(
            Path::new(GRUB_EDITENV),
            &[env_path.as_os_str(), OsStr::new("list")],
        )?;
        let selection = format!("{GRUB_NEXT_ENTRY_VARIABLE}=");
        if !output.lines().any(|line| line.starts_with(&selection)) {
            return Ok(());
        }
        self.runner.output(
            Path::new(GRUB_EDITENV),
            &[
                env_path.as_os_str(),
                OsStr::new("unset"),
                OsStr::new(GRUB_NEXT_ENTRY_VARIABLE),
            ],
        )?;
        Ok(())
    }

    fn grub_path(&self, path: &Path) -> Result<String, BootError> {
        let output = self
            .runner
            .output(Path::new(GRUB_MKRELPATH), &[path.as_os_str()])?;
        let value = output.trim();
        if !value.starts_with('/')
            || value.len() > 1024
            || !value
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"/@._+-=".contains(&byte))
        {
            return Err(BootError::new(
                BootErrorCode::UnsafeOutput,
                "grub-mkrelpath returned an unsafe recovery path",
            ));
        }
        Ok(value.to_string())
    }
}

fn validate_machine_credential(
    regular: bool,
    owner: u32,
    mode: u32,
    size: u64,
) -> Result<(), BootError> {
    if !regular || owner != 0 || mode & 0o7777 != 0o600 || size != 64 {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "The internal boot credential must be a root-owned mode-0600 regular 64-byte file",
        ));
    }
    Ok(())
}

fn initramfs_listing_contains(output: &str, required: &str) -> bool {
    output.lines().any(|line| {
        let line = line.trim();
        if line == required {
            return true;
        }

        let fields = line.split_whitespace().collect::<Vec<_>>();
        let Some(mode) = fields.first() else {
            return false;
        };
        if !matches!(
            mode.as_bytes().first().copied(),
            Some(b'-' | b'b' | b'c' | b'd' | b'l' | b'p' | b's')
        ) {
            return false;
        }

        let member = if fields.len() >= 3 && fields[fields.len() - 2] == "->" {
            fields.get(fields.len() - 3).copied()
        } else {
            fields.last().copied()
        };
        member == Some(required)
    })
}

fn ensure_regular_file(path: &Path) -> Result<(), BootError> {
    let metadata = std::fs::symlink_metadata(path).map_err(|error| {
        BootError::new(
            BootErrorCode::InvalidDeployment,
            format!(
                "Recovery boot artifact {} is unavailable: {error}",
                path.display()
            ),
        )
    })?;
    if metadata.file_type().is_file() {
        Ok(())
    } else {
        Err(BootError::new(
            BootErrorCode::InvalidDeployment,
            format!(
                "Recovery boot artifact {} is not a regular file",
                path.display()
            ),
        ))
    }
}

fn read_kernel_release(path: &Path) -> Result<String, BootError> {
    let value = fs::read_to_string(path).map_err(|error| {
        BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("Could not read the running kernel release: {error}"),
        )
    })?;
    let value = value.trim();
    validate_kernel_release(value)?;
    Ok(value.to_string())
}

fn validate_kernel_release(value: &str) -> Result<(), BootError> {
    if value.is_empty()
        || value.len() > 128
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._+-".contains(&byte))
    {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "The running kernel release is unsafe",
        ));
    }
    Ok(())
}

pub(crate) fn copy_regular_file_atomic(
    source: &Path,
    target: &Path,
    mode: u32,
) -> Result<(), BootError> {
    ensure_regular_file(source)?;
    let parent = target.parent().ok_or_else(|| {
        BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "Recovery artifact has no parent directory",
        )
    })?;
    let temporary = parent.join(format!(
        ".{}.{}.tmp",
        target.file_name().unwrap_or_default().to_string_lossy(),
        uuid::Uuid::new_v4().hyphenated()
    ));
    let result = (|| -> std::io::Result<()> {
        let mut input = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(source)?;
        let mut output = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(mode)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temporary)?;
        std::io::copy(&mut input, &mut output)?;
        output.flush()?;
        output.sync_all()?;
        fs::rename(&temporary, target)?;
        OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_CLOEXEC | libc::O_DIRECTORY | libc::O_NOFOLLOW)
            .open(parent)?
            .sync_all()
    })();
    if let Err(error) = result {
        let _ = fs::remove_file(&temporary);
        return Err(BootError::new(
            BootErrorCode::CommandFailed,
            format!("Could not provision {}: {error}", target.display()),
        ));
    }
    Ok(())
}

pub(crate) fn ensure_protected_executable(path: &Path) -> Result<(), BootError> {
    ensure_regular_file(path)?;
    let mode = fs::symlink_metadata(path)
        .map_err(|error| {
            BootError::new(
                BootErrorCode::InvalidDeployment,
                format!("Could not inspect {}: {error}", path.display()),
            )
        })?
        .permissions()
        .mode();
    if mode & 0o111 == 0 || mode & 0o022 != 0 {
        return Err(BootError::new(
            BootErrorCode::InvalidDeployment,
            format!(
                "Recovery confirmation artifact {} is not a protected executable",
                path.display()
            ),
        ));
    }
    Ok(())
}

fn ensure_executable_filesystem(path: &Path) -> Result<(), BootError> {
    let path = std::ffi::CString::new(path.as_os_str().as_bytes()).map_err(|_| {
        BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "Recovery artifact path contains an embedded NUL byte",
        )
    })?;
    let mut values = std::mem::MaybeUninit::<libc::statvfs>::uninit();
    if unsafe { libc::statvfs(path.as_ptr(), values.as_mut_ptr()) } != 0 {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!(
                "Could not inspect recovery artifact mount flags: {}",
                std::io::Error::last_os_error()
            ),
        ));
    }
    let values = unsafe { values.assume_init() };
    validate_executable_mount_flags(values.f_flag)
}

fn validate_executable_mount_flags(flags: libc::c_ulong) -> Result<(), BootError> {
    if flags & libc::ST_NOEXEC != 0 {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "The snapshot store is mounted noexec and cannot host the trusted recovery confirmation engine",
        ));
    }
    Ok(())
}

pub(crate) fn hash_regular_file(path: &Path) -> Result<String, BootError> {
    ensure_regular_file(path)?;
    let mut file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
        .open(path)
        .map_err(|error| {
            BootError::new(
                BootErrorCode::InvalidDeployment,
                format!("Could not open {}: {error}", path.display()),
            )
        })?;
    let mut hasher = Sha256::new();
    let mut buffer = [0_u8; 128 * 1024];
    loop {
        let count = file.read(&mut buffer).map_err(|error| {
            BootError::new(
                BootErrorCode::InvalidDeployment,
                format!("Could not hash {}: {error}", path.display()),
            )
        })?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn verify_digest(path: &Path, expected: &str, name: &str) -> Result<(), BootError> {
    if hash_regular_file(path)? == expected {
        Ok(())
    } else {
        Err(BootError::new(
            BootErrorCode::InvalidDeployment,
            format!("The provisioned {name} no longer matches the rollback transaction"),
        ))
    }
}

fn ensure_real_directory(path: &Path, create: bool) -> Result<(), BootError> {
    match fs::symlink_metadata(path) {
        Ok(metadata) if metadata.file_type().is_dir() => Ok(()),
        Ok(_) => Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("{} is not a real directory", path.display()),
        )),
        Err(error) if create && error.kind() == std::io::ErrorKind::NotFound => {
            fs::DirBuilder::new()
                .mode(0o700)
                .create(path)
                .map_err(|error| {
                    BootError::new(
                        BootErrorCode::UnsupportedEnvironment,
                        format!("Could not create {}: {error}", path.display()),
                    )
                })
        }
        Err(error) => Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("Could not inspect {}: {error}", path.display()),
        )),
    }
}

fn validate_environment_file(path: &Path) -> Result<(), BootError> {
    let metadata = fs::symlink_metadata(path).map_err(|error| {
        BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("Could not inspect {}: {error}", path.display()),
        )
    })?;
    if !metadata.file_type().is_file() || metadata.len() != 1024 {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            "The external GRUB environment is not a regular 1024-byte environment block",
        ));
    }
    Ok(())
}

fn protect_environment_file(path: &Path) -> Result<(), BootError> {
    validate_environment_file(path)?;
    let permissions = fs::symlink_metadata(path)
        .map_err(|error| {
            BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                format!("Could not inspect {}: {error}", path.display()),
            )
        })?
        .permissions();

    // The ESP is VFAT. Its apparent Unix mode is synthesized from fmask and
    // chmod(2) can return EROFS even while the filesystem is mounted rw. Do
    // not require an operation the filesystem cannot represent: the security
    // property we need is that only root can change the environment block.
    if permissions.mode() & 0o022 == 0 {
        return Ok(());
    }

    fs::set_permissions(path, fs::Permissions::from_mode(0o600)).map_err(|error| {
        BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("Could not protect {}: {error}", path.display()),
        )
    })?;
    let hardened = fs::symlink_metadata(path)
        .map_err(|error| {
            BootError::new(
                BootErrorCode::UnsupportedEnvironment,
                format!("Could not re-check {}: {error}", path.display()),
            )
        })?
        .permissions();
    if hardened.mode() & 0o022 != 0 {
        return Err(BootError::new(
            BootErrorCode::UnsupportedEnvironment,
            format!("{} is writable by non-root users", path.display()),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::os::unix::fs::symlink;

    use chrono::Utc;

    use crate::DEPLOYMENT_SCHEMA_VERSION;
    use crate::model::{DeploymentId, DeploymentKind, DeploymentRecord};
    use crate::transaction::{RollbackTransaction, TransactionStore};

    use super::*;

    #[derive(Clone)]
    struct FakeTools {
        env: String,
        unsafe_path: bool,
        calls: std::sync::Arc<std::sync::Mutex<Vec<String>>>,
    }

    impl BootToolRunner for FakeTools {
        fn output(&self, program: &Path, arguments: &[&OsStr]) -> Result<String, BootError> {
            self.calls.lock().unwrap().push(format!(
                "{} {}",
                program.display(),
                arguments
                    .iter()
                    .map(|argument| argument.to_string_lossy())
                    .collect::<Vec<_>>()
                    .join(" ")
            ));
            if program == Path::new(GRUB_EDITENV) {
                return Ok(self.env.clone());
            }
            if program == Path::new(LSINITRD) {
                if arguments.first() == Some(&OsStr::new("--file")) {
                    return Ok(RECOVERY_PROTOCOL_VERSION.to_string());
                }
                return Ok(format!(
                    "{INITRAMFS_SCRIPT}\n{INITRAMFS_BINARY}\n{INITRAMFS_CONFIRM_BINARY}\n{INITRAMFS_PROTOCOL}\n{}\n",
                    INITRAMFS_REQUIRED_TOOLS.join("\n")
                ));
            }
            let path = Path::new(arguments[0]);
            if self.unsafe_path {
                Ok("/safe\nlinux /injected".into())
            } else {
                Ok(format!(
                    "/{}\n",
                    path.file_name().unwrap().to_string_lossy()
                ))
            }
        }
    }

    struct Environment {
        root: PathBuf,
        transaction: RollbackTransaction,
    }

    impl Environment {
        fn new() -> Self {
            let root = std::env::temp_dir()
                .join(format!("snapshots-manager-boot-{}", uuid::Uuid::new_v4()));
            fs::create_dir_all(root.join("metadata")).unwrap();
            fs::create_dir_all(root.join("transactions")).unwrap();
            let target = DeploymentRecord {
                schema_version: DEPLOYMENT_SCHEMA_VERSION,
                id: DeploymentId::new(),
                parent_id: None,
                kind: DeploymentKind::Manual,
                state: DeploymentState::Ready,
                created_at: Utc::now(),
                title: "Target".into(),
                reason: "Boot integration test".into(),
                schedule_id: None,
                snapshot_uuid: Some("aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb".into()),
                snapshot_parent_uuid: None,
                kernel_release: Some("test-kernel".into()),
                initramfs_sha256: Some("a".repeat(64)),
                boot_artifact_sha256: Some("b".repeat(64)),
                dpkg_status_sha256: Some("c".repeat(64)),
                mok_certificate_sha256: None,
                pinned: false,
                failure: None,
            };
            fs::write(
                root.join("metadata").join(format!("{}.json", target.id)),
                serde_json::to_vec(&target).unwrap(),
            )
            .unwrap();
            let recovery_boot = root.join(RECOVERY_BOOT_DIRECTORY);
            fs::create_dir_all(&recovery_boot).unwrap();
            let kernel = recovery_boot.join(RECOVERY_KERNEL);
            let initramfs = recovery_boot.join(RECOVERY_INITRAMFS);
            let confirm = recovery_boot.join(RECOVERY_CONFIRM);
            fs::write(&kernel, "kernel").unwrap();
            fs::write(&initramfs, "initramfs").unwrap();
            fs::write(&confirm, "confirm").unwrap();
            fs::set_permissions(&confirm, fs::Permissions::from_mode(0o700)).unwrap();
            let mut transaction = RollbackTransaction::new(
                target.id,
                DeploymentId::new(),
                "dddddddd-1111-4222-8333-eeeeeeeeeeee",
                "test-kernel",
                hash_regular_file(&kernel).unwrap(),
                hash_regular_file(&initramfs).unwrap(),
                hash_regular_file(&confirm).unwrap(),
            );
            transaction.use_continue_boot_protocol();
            transaction
                .transition(RollbackPhase::Armed, Utc::now())
                .unwrap();
            TransactionStore::new(&root).create(&transaction).unwrap();
            Self { root, transaction }
        }
    }

    impl Drop for Environment {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.root).unwrap();
        }
    }

    #[test]
    fn external_environment_block_must_be_readable_and_safe() {
        let root = std::env::temp_dir();
        let supported = BootIntegration::new(
            &root,
            FakeTools {
                env: "btrfs_snapshots_manager_next_entry=safe\n".into(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        assert_eq!(
            supported.verify_external_environment_block().unwrap(),
            GRUB_EXTERNAL_ENVIRONMENT
        );
        let unsupported = BootIntegration::new(
            &root,
            FakeTools {
                env: "invalid-line".into(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        assert_eq!(
            unsupported
                .verify_external_environment_block()
                .unwrap_err()
                .code,
            BootErrorCode::UnsafeOutput
        );
    }

    #[test]
    fn noexec_snapshot_store_is_rejected_before_a_restore_is_armed() {
        assert!(validate_executable_mount_flags(0).is_ok());
        assert_eq!(
            validate_executable_mount_flags(libc::ST_NOEXEC)
                .unwrap_err()
                .code,
            BootErrorCode::UnsupportedEnvironment
        );
    }

    #[test]
    fn lsinitrd_member_parser_preserves_symlink_names() {
        let output = concat!(
            "-rwxr-xr-x 1 root root 4854 Jan 1 00:00 ",
            "var/lib/dracut/hooks/pre-mount/50-anduinos-btrfs-snapshots-manager.sh\n",
            "lrwxrwxrwx 1 root root 30 Jan 1 00:00 ",
            "usr/bin/cat -> ../lib/cargo/bin/coreutils/cat\n",
        );
        assert!(initramfs_listing_contains(output, INITRAMFS_SCRIPT));
        assert!(initramfs_listing_contains(output, "usr/bin/cat"));
        assert!(!initramfs_listing_contains(
            output,
            "../lib/cargo/bin/coreutils/cat"
        ));
    }

    #[test]
    fn provisions_snapshot_external_versioned_recovery_artifacts() {
        let root = std::env::temp_dir().join(format!(
            "snapshots-manager-recovery-boot-{}",
            uuid::Uuid::new_v4()
        ));
        let store = root.join("store");
        let boot = root.join("boot");
        fs::create_dir_all(&store).unwrap();
        fs::create_dir_all(&boot).unwrap();
        let release = root.join("osrelease");
        fs::write(&release, "7.0.0-test\n").unwrap();
        fs::write(boot.join("vmlinuz-7.0.0-test"), "trusted-kernel").unwrap();
        fs::write(boot.join("initrd.img-7.0.0-test"), "trusted-initramfs").unwrap();
        let confirm = root.join("confirm");
        fs::write(&confirm, "trusted-confirm").unwrap();
        fs::set_permissions(&confirm, fs::Permissions::from_mode(0o755)).unwrap();
        let integration = BootIntegration::new(
            &store,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        let artifacts = integration
            .provision_recovery_boot_artifacts_from(&release, &boot, &confirm)
            .unwrap();
        assert_eq!(artifacts.kernel_release, "7.0.0-test");
        assert_eq!(
            fs::read_to_string(store.join("recovery-boot/vmlinuz")).unwrap(),
            "trusted-kernel"
        );
        assert_eq!(
            fs::read_to_string(store.join("recovery-boot/initrd.img")).unwrap(),
            "trusted-initramfs"
        );
        assert_eq!(
            fs::read_to_string(store.join("recovery-boot/confirm")).unwrap(),
            "trusted-confirm"
        );
        assert_eq!(artifacts.kernel_sha256.len(), 64);
        assert_eq!(artifacts.initramfs_sha256.len(), 64);
        assert_eq!(artifacts.confirm_sha256.len(), 64);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn external_environment_file_has_exact_shape() {
        let root = std::env::temp_dir().join(format!(
            "snapshots-manager-grubenv-shape-{}",
            uuid::Uuid::new_v4()
        ));
        fs::create_dir(&root).unwrap();

        let valid = root.join("valid");
        fs::write(&valid, vec![b'#'; 1024]).unwrap();
        validate_environment_file(&valid).unwrap();

        let short = root.join("short");
        fs::write(&short, vec![b'#'; 1023]).unwrap();
        assert_eq!(
            validate_environment_file(&short).unwrap_err().code,
            BootErrorCode::UnsupportedEnvironment
        );

        let linked = root.join("linked");
        symlink(&valid, &linked).unwrap();
        assert_eq!(
            validate_environment_file(&linked).unwrap_err().code,
            BootErrorCode::UnsupportedEnvironment
        );

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn external_environment_file_must_not_be_writable_by_non_root_users() {
        let root = std::env::temp_dir().join(format!(
            "snapshots-manager-grubenv-permissions-{}",
            uuid::Uuid::new_v4()
        ));
        fs::create_dir(&root).unwrap();
        let environment = root.join("environment");
        fs::write(&environment, vec![b'#'; 1024]).unwrap();
        fs::set_permissions(&environment, fs::Permissions::from_mode(0o666)).unwrap();

        protect_environment_file(&environment).unwrap();
        assert_eq!(
            fs::symlink_metadata(&environment)
                .unwrap()
                .permissions()
                .mode()
                & 0o022,
            0
        );

        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn emits_transaction_bound_grub_entry() {
        let environment = Environment::new();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        let entry = integration.recovery_menu_entry().unwrap().unwrap();
        assert!(entry.contains(&environment.transaction.grub_entry_id));
        assert!(entry.contains(&format!(
            "anduinos.btrfs_snapshots_manager={}",
            environment.transaction.id
        )));
        assert!(entry.contains("rootflags=subvol=@root"));
        assert!(entry.contains("/vmlinuz"));
        assert!(entry.contains("/initrd.img"));
        assert!(entry.contains("anduinos.btrfs_snapshots_manager_protocol=2"));
        assert!(entry.contains("set btrfs_snapshots_manager_next_entry="));
        assert!(entry.contains("save_env -f \"($btrfs_snapshots_manager_esp)"));
    }

    #[test]
    fn restarting_recovery_does_not_rearm_its_grub_selector() {
        let mut environment = Environment::new();
        environment.transaction.schema_version = 7;
        environment.transaction.recovery_protocol_version = 3;
        environment.transaction.target_kernel_release = Some("test-kernel".into());
        TransactionStore::new(&environment.root)
            .update(&environment.transaction)
            .unwrap();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );

        // Both encrypted and plain Home restores keep the current grub.cfg.
        // The recovery entry must not select itself again after its disk switch.
        for machine_key in [None, Some("/@root/etc/anduinos-luks/machine.key")] {
            let entry = integration
                .recovery_menu_entry_with_key(machine_key)
                .unwrap()
                .unwrap();
            assert!(entry.contains("anduinos.btrfs_snapshots_manager_protocol=3"));
            assert!(!entry.contains("set btrfs_snapshots_manager_next_entry="));
            assert!(!entry.contains("save_env"));
        }
    }

    #[test]
    fn encrypted_rollback_appends_the_ram_credential_after_the_verified_initramfs() {
        let environment = Environment::new();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        let plain = integration.recovery_menu_entry().unwrap().unwrap();
        assert!(!plain.contains("newc:"));
        let encrypted = integration
            .recovery_menu_entry_with_key(Some("/@root/etc/anduinos-luks/machine.key"))
            .unwrap()
            .unwrap();
        assert!(encrypted.contains(
            "initrd /initrd.img newc:/anduinos-unlock.key:/@root/etc/anduinos-luks/machine.key\n"
        ));
        assert_eq!(encrypted.matches("newc:").count(), 1);
        assert!(encrypted.contains(&environment.transaction.grub_entry_id));
    }

    #[test]
    fn internal_boot_credential_requires_the_installer_file_shape() {
        assert!(validate_machine_credential(true, 0, 0o100600, 64).is_ok());
        for (regular, owner, mode, size) in [
            (false, 0, 0o120600, 64),
            (true, 1000, 0o100600, 64),
            (true, 0, 0o100644, 64),
            (true, 0, 0o100600, 63),
            (true, 0, 0o100600, 65),
        ] {
            assert!(validate_machine_credential(regular, owner, mode, size).is_err());
        }
    }

    #[test]
    fn refuses_recovery_artifacts_changed_after_the_transaction_was_armed() {
        let environment = Environment::new();
        fs::write(
            environment.root.join("recovery-boot/initrd.img"),
            "tampered-initramfs",
        )
        .unwrap();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        assert_eq!(
            integration.recovery_menu_entry().unwrap_err().code,
            BootErrorCode::InvalidDeployment
        );
    }

    #[test]
    fn refuses_confirmation_artifact_changed_after_the_transaction_was_armed() {
        let environment = Environment::new();
        fs::write(
            environment.root.join("recovery-boot/confirm"),
            "tampered-confirmation-engine",
        )
        .unwrap();
        fs::set_permissions(
            environment.root.join("recovery-boot/confirm"),
            fs::Permissions::from_mode(0o700),
        )
        .unwrap();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: false,
                calls: Default::default(),
            },
        );
        assert_eq!(
            integration.recovery_menu_entry().unwrap_err().code,
            BootErrorCode::InvalidDeployment
        );
    }

    #[test]
    fn rejects_multiline_grub_paths() {
        let environment = Environment::new();
        let integration = BootIntegration::new(
            &environment.root,
            FakeTools {
                env: String::new(),
                unsafe_path: true,
                calls: Default::default(),
            },
        );
        assert_eq!(
            integration.recovery_menu_entry().unwrap_err().code,
            BootErrorCode::UnsafeOutput
        );
    }

    #[test]
    fn arms_only_the_transaction_bound_grub_entry() {
        let environment = Environment::new();
        let tools = FakeTools {
            env: String::new(),
            unsafe_path: false,
            calls: Default::default(),
        };
        let integration = BootIntegration::new(&environment.root, tools.clone());
        assert_eq!(
            integration.arm_pending_once().unwrap(),
            environment.transaction.grub_entry_id
        );
        assert!(tools.calls.lock().unwrap().iter().any(|call| {
            call == &format!(
                "{GRUB_EDITENV} {GRUB_EXTERNAL_ENVIRONMENT} set {GRUB_NEXT_ENTRY_VARIABLE}={}",
                environment.transaction.grub_entry_id
            )
        }));
    }

    #[test]
    fn clearing_an_absent_one_shot_selector_is_idempotent() {
        let tools = FakeTools {
            env: String::new(),
            unsafe_path: false,
            calls: Default::default(),
        };
        BootIntegration::new(std::env::temp_dir(), tools.clone())
            .clear_pending_once()
            .unwrap();
        assert_eq!(tools.calls.lock().unwrap().len(), 1);
    }

    #[test]
    fn clearing_a_present_one_shot_selector_calls_grub_editenv() {
        let tools = FakeTools {
            env: format!("{GRUB_NEXT_ENTRY_VARIABLE}=recovery-entry\n"),
            unsafe_path: false,
            calls: Default::default(),
        };
        BootIntegration::new(std::env::temp_dir(), tools.clone())
            .clear_pending_once()
            .unwrap();
        assert!(tools.calls.lock().unwrap().iter().any(|call| {
            call == &format!(
                "{GRUB_EDITENV} {GRUB_EXTERNAL_ENVIRONMENT} unset {GRUB_NEXT_ENTRY_VARIABLE}"
            )
        }));
    }
    #[test]
    fn old_snapshot_protocol_is_allowed_only_with_the_running_kernel() {
        #[derive(Clone)]
        struct ProtocolTools(u32);
        impl BootToolRunner for ProtocolTools {
            fn output(&self, _: &Path, _: &[&OsStr]) -> Result<String, BootError> {
                Ok(self.0.to_string())
            }
        }
        let environment = Environment::new();
        let mut target = DeploymentStore::new(&environment.root)
            .load_record(environment.transaction.target_deployment_id)
            .unwrap();
        let release = read_kernel_release(Path::new(KERNEL_RELEASE)).unwrap();
        let boot = environment
            .root
            .join("deployments")
            .join(target.id.to_string())
            .join("root/boot");
        fs::create_dir_all(&boot).unwrap();
        fs::write(boot.join(format!("initrd.img-{release}")), "old image").unwrap();
        fs::write(boot.join(format!("vmlinuz-{release}")), "kernel").unwrap();
        symlink(format!("vmlinuz-{release}"), boot.join("vmlinuz")).unwrap();
        target.kernel_release = Some("recorded-running-kernel".into());
        assert_eq!(
            BootIntegration::new(&environment.root, ProtocolTools(2))
                .target_recovery_protocol(&target)
                .unwrap(),
            2
        );
        fs::remove_file(boot.join("vmlinuz")).unwrap();
        symlink("vmlinuz-different-kernel", boot.join("vmlinuz")).unwrap();
        fs::write(boot.join("vmlinuz-different-kernel"), "kernel").unwrap();
        fs::write(boot.join("initrd.img-different-kernel"), "old image").unwrap();
        assert!(
            BootIntegration::new(&environment.root, ProtocolTools(2))
                .target_recovery_protocol(&target)
                .is_err()
        );
        assert_eq!(
            BootIntegration::new(&environment.root, ProtocolTools(3))
                .target_recovery_protocol(&target)
                .unwrap(),
            3
        );
        assert!(
            BootIntegration::new(&environment.root, ProtocolTools(4))
                .target_recovery_protocol(&target)
                .is_err()
        );
    }
}
