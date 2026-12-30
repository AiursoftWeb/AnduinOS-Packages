# Recovery scope and trust boundaries

Disk Snapshots Manager has two local snapshot streams: System Recovery owns
`@root`; Personal Files Recovery owns `@home`. Both expose their protected
**New OS** baseline, read-only browsing, and administrator-authorized rollback
on restart. Ordinary rollback changes only the selected scope. Home rollback
affects every user's Home, verifies account-directory UID/GID compatibility,
and preserves the current root UUID. A combined factory reset changes both
scopes only when **Roll back user data** is selected.

Replacement runs in initramfs with protected-old-subvolume and automatic-revert
guarantees. The affected scopes receive safety snapshots before reboot, and all
snapshot history is retained. The old active subvolumes are cleaned up only after
confirmation; this does not delete their safety snapshots. This workflow is not
secure erasure and must not be advertised for disposing of a device.

## Personal Files are read by descriptor, never written by root

The recovery store is root-owned and mode `0700`. The desktop never receives a
store path and cannot browse another local user's Home history.

1. The GUI supplies a verified Home snapshot ID and bounded relative source path.
   It never supplies a destination path to the helper.
2. The helper anchors lookup at the verified snapshot root and resolves every
   component with `openat2(2)` using `RESOLVE_BENEATH`,
   `RESOLVE_NO_MAGICLINKS`, and a no-symlink policy. Absolute paths, `..`, control
   bytes, devices, sockets, FIFOs, and mount crossings are rejected.
3. Directory listing is a separate bounded metadata operation. A snapshot read
   lock prevents deletion while a listing or descriptor export is active.
4. A regular file is returned as a read-only Unix file descriptor after the
   caller authorization required by policy. No shared temporary tree or
   persistent mount is created.
5. The unprivileged GTK process chooses and writes the destination. Single-file
   recovery writes a private sibling temporary file, synchronizes it, and
   atomically replaces the selected name, so a failed stream does not truncate
   an existing destination.
6. Folder recovery creates a fresh destination tree as the desktop user. It does
   not merge with or overwrite an existing folder, follow links, or recreate
   special files.

## System snapshot browsing is administrator-only

Browsing a System snapshot or inspecting `@root` System File History begins with
administrator Polkit authorization (`restore-snapshot`, exposed over system
D-Bus only to `root` and members of `sudo`) and an opaque browse lease bound to
the caller's `(UID, PID, process start_time)`.

1. Single-snapshot browsing (`BeginSystemSnapshotBrowse`) binds a lease to one
   verified deployment ID (up to 4 hours). Multi-snapshot System File History
   and snapshot switching (`BeginSystemHistoryBrowse`) bind a shorter-lived
   read-only lease (up to 1 hour) across ready system deployments so the user
   authenticates once per window.
2. The helper caps concurrent active leases, prunes expired leases and leases
   whose owning `(PID, start_time)` process has exited, and rejects cross-UID,
   cross-PID, or PID-reuse callers. Closing the window releases its lease
   asynchronously via `EndSystemSnapshotBrowse` once the last window sharing
   that lease closes.
3. After the user chooses a destination, every explicit copy operation obtains a
   separate administrator-authorized single-deployment export lease; one folder
   copy uses one export lease for its bounded traversal.
4. The helper validates every listing and file descriptor through `openat2(2)`
   with `RESOLVE_BENEATH`, `RESOLVE_NO_SYMLINKS`, `RESOLVE_NO_MAGICLINKS`, and
   `RESOLVE_NO_XDEV`, opening candidate files with `O_NONBLOCK` before verifying
   that the descriptor refers to a regular file so FIFOs cannot stall the
   privileged helper. Devices, sockets, FIFOs, and symlinks are never exported.
5. Desktop browsing never overwrites live `@root` files directly. The helper
   only provides read-only descriptors; destination selection and writing remain
   in the unprivileged GTK process (exporting copies to Home) or through atomic
   System Rollback via the trusted recovery coordinator.

## Nautilus only activates the unprivileged application

The Nautilus 4 extension exposes focused actions for safe local `@home` and
`@root` paths without performing any snapshot I/O or system-bus D-Bus calls:

1. **Personal `@home`**:
   - Right-clicking a single regular file shows **Previous Versions…**
     (`selection` mode, opening File History timeline + Diff).
   - Right-clicking a folder, empty folder background, or multiple items that
     all share the same local `@home` parent directory shows **Restore Earlier
     or Deleted Files…** (`folder` mode, opening File Time Machine at that
     folder).
2. **System `@root`** (administrators in `sudo` / `root` only):
   - Right-clicking a single regular file on the local `@root` filesystem
     (`st_dev == lstat("/").st_dev`, outside excluded mount/virtual prefixes
     `/home`, `/proc`, `/sys`, `/dev`, `/run`, `/tmp`, `/.snapshots`, `/mnt`,
     `/media`, `/lost+found`, `/cdrom`, `/var/tmp`, `/var/run`, `/var/log`,
     `/var/lib/containers`, `/var/lib/libvirt`, and `/boot/efi`) shows
     **View System File History…** (`system-selection` mode).
   - Right-clicking a valid `@root` directory or its empty background shows
     **Browse System Folder in Snapshots…** (`system-folder` mode).
3. Remote/GVfs locations, Trash, special files (FIFOs/sockets/devices), paths
   on other mounts, and paths containing symbolic links in any component are
   silently hidden.

Activation sends `(mode, URI)` to the session `file-history` GApplication
action. Disk Snapshots Manager canonicalizes and re-validates every constraint
(URI scheme, no symlinks, containment, `st_dev` match, excluded prefixes, and
regular-file/directory kind) before converting it to a relative path. The
extension never contacts the system bus helper and the URI is not placed in
process arguments.

## Rollback boundary

The GUI may request verification, display helper-owned facts, and request a
rollback transaction. It cannot declare a snapshot safe, create the fallback,
modify GRUB, or perform the root switch. Those decisions remain in the trusted
recovery engine and helper. If target verification or fallback preparation
fails, no restart is scheduled. Until restart, the pending transaction can be
cancelled through the helper.

The running kernel, verified initramfs and confirmation executable are frozen in
the snapshot-external recovery store before the one-shot GRUB entry is armed.
Protocol 3 records a completed disk switch and restarts after sync/unmount. The
next ordinary GRUB boot loads the restored root's kernel/initramfs and records a
distinct target boot ID. Only that boot can confirm success. Failed target boots
revert the protected root on a later recovery-hook boot and restart again.
The selector is consumed once; it is not a persistent firmware boot entry.

Schemas 1–6 retain their original reconciliation semantics. Old protocol-2
snapshots can still use the same-kernel path. Old cross-kernel targets are refused
before any new safety snapshot or boot selector write; use Live Rescue Center or
independent RE instead. No historical snapshot is modified. Protocol 3 freezes
the confirmation executable once and validates its bound digest on both boots,
rather than replacing it with an older executable from the restored initrd.
The transient unit remains in `/run`, while its executable remains in the external
store so `/run` may stay `noexec`. A kernel/initrd that never reaches the recovery
hook cannot perform automatic fallback; it needs an explicit rescue boot.

Initramfs detects the root filesystem itself and never depends on a shell variable
computed—but not exported—by another early-boot process. An explicit recovery
request that cannot enter the matching recovery protocol fails visibly. The engine
persists its boot ID, attempt counter, and last synchronized filesystem checkpoint;
userspace treats a requested boot that reached userspace without initramfs entry as
a failed transaction, restores safe deployment states, and archives the diagnostic.
Unsupported armed protocol-1 transactions encountered during a package upgrade
are cancelled and archived instead of being interpreted by incompatible code.
Schema-6/protocol-2 transactions retain their original continue-boot behavior;
newly scheduling such a snapshot is limited to the same default kernel ABI.
Already-applied legacy transactions remain readable only for identity-checked
confirmation, reversion, and terminal cleanup.

Release claims for this boundary require numbered evidence rather than an
informal successful boot. The release ledger in
[ROLLBACK-RELEASE-TEST-PLAN.md](ROLLBACK-RELEASE-TEST-PLAN.md) records normal
current confirmation, legacy reconciliation, automatic fallback, Secure Boot,
and every hard-power-loss checkpoint. A restored package or executable proves
only that initramfs activated the target root; terminal `confirmed` history,
userspace service success, an empty one-shot selector, and cleanup of staging
roots are separate pass conditions.

Snapshot list and refresh operations only read a bounded, non-authoritative size
cache. They never recursively scan Btrfs extents. An explicit Properties request
may read an already available level-zero qgroup; it does not enable quotas or force
a quota rescan, and an unavailable qgroup is shown as unknown.

## Automatic Btrfs integrity maintenance boundary

Automatic integrity checks (`anduinos-btrfs-snapshots-manager-scrub.timer`)
target only the mounted root Btrfs filesystem identified by its FSID. External
disks, removable media, and non-root Btrfs filesystems are never scrubbed
automatically, and non-Btrfs hosts exit cleanly with no side effects.

1. Writable mounts run native Btrfs online checksum verification and
   redundant-copy self-healing inside the short-lived `systemd_worker` unit,
   keeping the long-lived D-Bus helper under `ProtectSystem=strict`. Read-only
   root mounts are never remounted writable, and `btrfs check --repair` is
   never invoked.
2. Automatic checks enforce a per-device kernel `scrub_speed_max` limit
   (default `50 MiB/s`, configurable in `/etc/anduinos-btrfs-snapshots-manager/automation.toml`)
   through `SpeedLimitGuard` and a persisted lease in
   `/var/lib/anduinos-btrfs-snapshots-manager/integrity-state.json`. Stricter
   administrator-configured device limits are preserved, limits are restored on
   normal exit, cancel, failure, or worker crash reconciliation, and inability
   to apply a speed limit defers the automatic run rather than scanning at full
   speed.
3. Automatic and manual checks on the same FSID are mutually exclusive;
   disabling automatic checks never affects manual checks.
4. Historical data-corruption alerts (`uncorrectable` and `repaired`) remain
   retained across subsequent clean checks so headless sessions receive one
   deduplicated notification on next desktop login, without conflating current
   check health with historical incidents.

Notification signals are a separate metadata-minimal channel. They contain only
the fixed scope and aggregate outcome/count information; snapshot titles,
caller identities, paths, and filenames are not sent to the desktop notifier.
