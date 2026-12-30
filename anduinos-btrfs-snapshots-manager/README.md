# Disk Snapshots Manager

Disk Snapshots Manager is the native GTK 4 and libadwaita recovery application
for AnduinOS. It has two equal, explicit destinations:

- **System Recovery** manages immutable system snapshots of the mandatory
  `@root` Btrfs subvolume.
- **Personal Files Recovery** manages immutable snapshots of the mandatory
  `@home` Btrfs subvolume.

Both pages use the same snapshot-list model: create now, configure automatic
snapshots, search, enter selection mode for one authenticated batch deletion,
and open the dedicated **File Time Machine** browser read-only or schedule a
safe rollback followed by a restart. File Time Machine provides a chronological
snapshot timeline rail with live search and status filter pills (`All`,
`Changed`, `Deleted`), a **Deleted Files** cross-snapshot aggregation view,
instant right-pane previews (text/code with unified diff, images with
side-by-side compare, and metadata with temporary-copy open for PDF and media), cancellable
non-destructive copy/restore with conflict resolution, and bounded incremental
rendering for large directories. System rollback changes only the system; Home
rollback changes all users' Home files and settings without replacing the
system. Both preserve snapshot history and create a safety snapshot before
rollback. Browsing does not require a restart.

## Product behavior

A snapshot may be protected permanently or be eligible for automatic cleanup.
Manual, scheduled, and package-change snapshots participate in cleanup by
default. A safety snapshot created before a rollback is protected while its
transaction is pending; afterward it can be deleted manually or by automatic cleanup.
On a new Btrfs installation, the installer creates exactly one pinned system
snapshot named **New OS** and a visible, pinned **New OS** `@home` snapshot after
target configuration has finished. These factory recovery points are excluded
from every automatic cleanup policy and cannot be renamed or unpinned. Factory
reset preserves `@home` by default; an explicit **Roll back user data** switch
restores all users' Home files and settings to their initial state while retaining
snapshot history. An additional **Delete all snapshot history** option also
restores Home and, only after the restored System and Home are confirmed, deletes
all managed non-factory System and Home snapshots, including pinned snapshots and
the new safety snapshots. Both original **New OS** recovery points are retained
for future factory resets. Old replaced subvolumes must finish cleanup before
this operation completes. Interrupted cleanup remains pending and retries; new
snapshots are paused until it finishes. Once confirmation starts history deletion,
the operation cannot be cancelled or reverted. Logs, containers, virtual machines,
other disks, and files outside the managed snapshot stores are outside this option.
This is recovery and snapshot-history deletion, not secure data erasure for device disposal.
Either factory snapshot may be deleted deliberately through a dedicated warning
that this disables factory recovery for that category.
The Control Panel opens this guarded workflow with `--factory-reset`. Disk
Snapshots Manager owns the preflight, confirmation, safety snapshot, one-shot
recovery boot, and restart; the Control Panel never performs a rollback itself.
Automatic cleanup uses explicit time buckets: keep everything in the recent window,
then one representative per day, week, month, and year. System and Home policies
are independent and use a configurable one-to-24-hour freshness interval.
Scheduled System and Home creation also shares a configurable free-space floor,
defaulting to 40 GiB. A timer run below that floor skips new automatic snapshots
without failing, still applies retention cleanup, and never changes manual,
package-boundary, or installer-owned factory snapshot behavior. Setting the floor
to 0 disables this additional guard without disabling the recovery engine's own
transaction-safety reserve. The automatic-snapshot window shows paused System
and Home scopes. A continuous low-space episode emits at most one desktop
notification, and the state clears after space recovers.

The systemd timer remains installed and enabled even when both automatic scopes
are off. Boot and calendar activations can occur within the helper's five-second
request window. Repeated scheduled requests then return a successful no-op rather
than failing the timer or issuing a failure notification; retention cleanup still
runs. Manual snapshot throttling and actual storage errors remain unchanged.
On every run the privileged helper compares the newest snapshot with the
configured freshness target under the same storage lock used for creation, so a
machine that was asleep or powered off creates at most one catch-up snapshot on the
next timer activation. The default package policy creates a system
snapshot before a real DPKG transaction and no post-transaction snapshot. Both package
boundaries and snapshot notifications are configured in Advanced Settings.
Advanced Settings now groups only snapshot policy and Btrfs maintenance. The
separate Information window groups mounted-file-system details with a read-only
Disk Health page. Disk Health uses the package's direct `smartmontools`
dependency and presents a bounded summary of overall S.M.A.R.T. health,
temperature, SSD endurance, cumulative NVMe reads and writes, power history,
and the relevant NVMe, SATA SSD, or mechanical-disk reliability counters only
for physical drives backing the current root Btrfs filesystem. Unsupported,
disabled, partial, and failed S.M.A.R.T. reports remain visibly distinct instead
of being treated as healthy zero values. External storage queries have hard
deadlines, and concurrent clients share a short-lived result instead of spawning
duplicate privileged device probes.
Disk Health also surfaces **File System Integrity** for the root Btrfs
filesystem. Automatic integrity maintenance is enabled by default via
`anduinos-btrfs-snapshots-manager-scrub.timer` (evaluated daily against a
30-day check interval and an initial 30-day grace period after first install,
so newly installed systems report a neutral *Not checked yet* state rather
than green health). Automatic checks scope exclusively to the root Btrfs FSID
(deduplicated across `/`, `/home`, `/.snapshots`, and `/var/log`) and never
scan unrelated Btrfs volumes or removable disks; non-Btrfs installations are
clean no-ops. Both automatic and manual scrubs run inside the isolated
`systemd_worker` without `-r` on writable mounts so Btrfs verifies checksums
and automatically repairs damaged Metadata DUP / RAID1 copies from valid
redundant copies, while never remounting read-only filesystems writable and
never running `btrfs check --repair`. Automatic checks enforce a per-device
`scrub_speed_max` read limit (default `50 MiB/s`, configurable from `10` to
`500 MiB/s` in Advanced settings) through a persisted speed-limit lease that
never loosens stricter administrator limits and restores original values on
completion, cancellation, failure, or abrupt worker termination; if the limit
cannot be applied, the run is deferred rather than falling back to unlimited
speed. Automatic runs defer on battery power by default, pause cleanly with a
resumable checkpoint on battery transition or sleep/suspend, and distinguish
explicit user cancellation (wait until the next cycle) from system
interruption (resume automatically). Clean runs, battery deferrals, sleep
interruptions, and user cancellations stay silent; repaired corruption emits
a normal warning notification (noting that corruption is a hardware
reliability signal), uncorrectable errors emit a persistent critical
notification, and repeated maintenance failures (3+ consecutive automatic
failures or non-battery deferrals) emit one maintenance alert per streak.
Alerts are persisted for headless catch-up and deduplicated per check event
per desktop user.

The unprivileged desktop notification listener runs as a supervised user
service. GNOME starts it at login, and opening the application also ensures it
is running, so installing or upgrading the package during an existing session
does not require signing out first.

Nautilus adds “Previous Versions…” for one local Home file and “Restore Earlier
or Deleted Files…” for a local Home folder, empty folder background, or
multi-selection sharing one Home parent directory. For administrators (members
of `sudo` or `root`), Nautilus also adds “View System File History…” for one
local `@root` regular file and “Browse System Folder in Snapshots…” for a local
`@root` folder or empty folder background outside virtual and excluded mount
prefixes. The extension only activates the unprivileged GApplication action. It
never contacts the system helper or puts a selected path on the process command
line.

## Safety boundary

The GTK process never performs privileged Btrfs operations. It consumes the
existing `org.anduinos.BtrfsSnapshotsManager.Helper` D-Bus contract, while the root helper and
Polkit policy remain the authority for creation, deletion, configuration,
system browsing, and rollback preparation.

A system rollback is prepared only after the target passes availability checks.
Every complete healthy system snapshot stays `ready` before, during, and after a
rollback, so the same golden image can be restored repeatedly by kiosks, labs,
and shared-machine fleets. Deployment metadata records only storage lifecycle;
rollback progress and outcomes live exclusively in the transaction ledger. Old
transaction-shaped deployment states are accepted as `ready` when upgrading and
never disable the Restore action.
The recovery engine protects the current system, then freezes the running kernel,
verified initramfs and confirmation executable in the snapshot-external store.
The one-shot GRUB entry **Start snapshot rollback (one-time)** starts this recovery image. Protocol 3 switches the selected
subvolumes, records completion, synchronizes/unmounts, and restarts immediately.
The normal GRUB menu then loads the restored system's own kernel and initramfs.
Only this separate target boot can confirm success. An unconfirmed target is
reverted on a subsequent recovery-hook boot, followed by another restart.
The target need not share the current kernel or retain its modules in the current
root. Both initrds must support the restart protocol; immutable snapshots are
never rewritten. Older protocol-2 snapshots retain their original same-kernel
path. For older cross-kernel snapshots, use Live Rescue Center from an installation
USB or the independent Recovery Environment. Existing transactions keep their
original protocol when upgrading. A kernel that cannot reach its recovery hook
still requires an explicit rescue boot. Encrypted disks may require unlocking
again after the additional restart.
Every synchronized subvolume switch has a durable checkpoint. The frozen,
transaction-bound confirmation executable is reused across the root switch,
including when the restored initramfs embeds an older package version.
Home rollback uses the same early-boot, power-loss-resumable switch for `@home`.
A Home-only transaction leaves the root subvolume unchanged and verifies its UUID.
Account home paths and UID/GID ownership must match the running system; this check
is repeated before early-boot replacement. A combined factory reset switches root
and Home together. Nested Btrfs subvolumes in Home block whole-Home rollback,
because ordinary snapshots do not recursively capture their data.
If the boot is not confirmed, the affected subvolumes revert.
History and factory baselines remain available. The implementation never
recursively deletes a mounted `/home`.
Completed and failed transactions are retained in `rollback-history` for diagnosis.
Old-root deletion is a separate, durable cleanup operation. Empty descendant
subvolumes are removed deepest-first; non-empty descendants are preserved in
`cleanup-pending` records and never keep a confirmed rollback in the global
pending transaction slot.
The rollback confirmation UI identifies which data changes and which stays unchanged, and states that
preparing a rollback arms an automatic 60-second restart countdown. Once armed,
the application offers only an immediate restart; it never presents a defer option
that could invite new writes to the soon-to-be-replaced system root. The GUI does
not replace helper-side validation.

Snapshot list refreshes never run Btrfs extent accounting. Cached size information
is non-authoritative; an explicit Properties request reads an existing level-zero
qgroup or, when quotas are off, measures only the selected snapshot with
`btrfs filesystem du`. Each available field is shown independently.

Historical files are opened through descriptor-confined helper operations with
strict read-size caps for inline previews and diffs, and bounded incremental
rendering for large directories. System-snapshot browsing and `@root` System
File History require administrator authorization and bind a read-only lease to
the caller's `(UID, PID, start_time)`. Home browsing is restricted to the
authenticated caller's own Home history. The helper never receives a
caller-selected destination path; the unprivileged GTK process writes ordinary
files and directories without following symbolic links or exporting special
files. See [docs/RECOVERY-SCOPE.md](docs/RECOVERY-SCOPE.md).

## Architecture and platform baseline

The release baseline is resolute-addon with GTK 4.10+, libadwaita 1.4+, Rust
`gtk4` 0.9, and `libadwaita` 0.7. Newer Adwaita APIs are intentionally not used.

- `src/btrfs-snapshots-manager/`: typed `adw::Application`, typed
  `adw::ApplicationWindow`, two snapshot pages, automation/settings, and file
  browsing/recovery.
- `src/btrfs-snapshots-manager-helper/`: privileged D-Bus adapter and policy enforcement.
- `src/anduinos-recovery-engine/`: GUI-independent trusted snapshot and safe
  rollback engine.
- `src/btrfs-snapshots-manager-scheduler/`: systemd-timer freshness and automatic cleanup worker.
- `src/btrfs-snapshots-manager-notifier/`: unprivileged session notification bridge.
- `src/snapshots-manager-common/`: shared automation, retention, layout, and metadata
  types.

Disk Snapshots Manager is distributed under [GPL-3.0-or-later](../LICENSE).

## Development and qualification

Run the non-destructive engineering gates from this package directory:

```bash
cargo fmt --manifest-path src/Cargo.toml --all -- --check
apkg test --profile anduinos-package-release-test
apkg test --profile gui
```

The `anduinos-package-release-test` profile is unprivileged. Its lifecycle
tests execute the package scripts against private boot, configuration, command,
and snapshot fixtures in a temporary directory; they do not require root,
mounts, Bubblewrap, or user namespaces. The `gui` profile constructs and
destroys the real Adw application on a headless GTK Broadway display with fatal
GTK criticals. The separate loopback recovery qualification
(`apkg test --profile root-loopback`) uses only a disposable sparse Btrfs image
and must run on a disposable test machine. Missing prerequisites fail the
selected profile.

After compiling a native recovery engine, run
`bash tests/check-engine.sh /path/to/engine` to check protocol
compatibility. This does not require a deb. The former installed-package
D-Bus/Polkit qualification was removed;
the source lifecycle tests do not claim equivalent end-to-end policy coverage.

Actual rebooting rollback, cancellation after reboot, fallback boot, and
power-loss qualification must be run only in a disposable VM with the exact
AnduinOS Btrfs layout, following [docs/VM-QUALIFICATION.md](docs/VM-QUALIFICATION.md).
They are deliberately not host-side package acceptance tests.

Release qualification procedures, the historical baseline, evidence template,
and incident roots are documented in
[docs/ROLLBACK-RELEASE-TEST-PLAN.md](docs/ROLLBACK-RELEASE-TEST-PLAN.md). Stop
after every rebooting lane and collect its evidence before arming another rollback.


## Encrypted snapshot rollback

The one-shot snapshot rollback entry has its own GRUB generator; Ubuntu's
`10_linux` does not generate it. Installer-created encrypted roots export
`GRUB_ANDUINOS_CRYPT_HANDOFF=y`, which also enables the rollback entry's existing
RAM-only credential handoff. The generator checks the encrypted-root abstraction
and the root-owned, mode-0600, 64-byte internal credential before emitting its
`newc:` reference after the verified recovery initramfs. GRUB reads this file
from encrypted `@root` at boot. No credential bytes are copied to the ESP or
the persistent recovery image. Unencrypted installations keep the original entry.

Disk passwords and emergency recovery keys belong to LUKS metadata outside
system snapshots. Rolling back a system must not restore retired keyslots. The
internal boot credential remains stable across credential changes so an older
root snapshot can still boot. Missing internal credentials remain an explicit
repair limitation; this change does not recreate or rotate them.
