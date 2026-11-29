# AnduinOS Recovery Environment

A small, independent kernel and initramfs for restoring AnduinOS Btrfs system
snapshots when the installed system cannot boot. ext4, XFS and F2FS roots can
also use RE to view system information and restart; snapshot actions are unavailable. An English graphical browser
reuses Disk Snapshots Manager's offline recovery engine: choose a snapshot,
confirm the rollback, then restart. Personal files remain unchanged. A text
menu remains available if graphical startup fails. The System Information tab
shows read-only boot, installed-system, storage and hardware details. Disk
encryption reports the target root partition, including an unlocked LUKS mapping;
it does not describe swap or other partitions. Unidentified or unsupported storage
is reported as unavailable. Unavailable hardware fields do not prevent recovery.
**Snapshot Current State** saves the
installed system before a rollback and refreshes the list. Until a snapshot has
been created successfully in this recovery session, rollback confirmation shows
a prominent data-loss warning. Snapshot creation requires readable installed
kernel, initramfs and package metadata; failures leave the warning in place.

This initial development package requires an unmounted, dedicated ext4 volume
labelled `AOS_RECOVERY` (at least 256 MiB) and an AnduinOS root using Btrfs
with the standard subvolume layout, ext4, XFS or F2FS. Non-Btrfs installations
explicitly select a recovery volume during initial deployment. The root may be a plain partition or the installer's single
LUKS2 partition; LVM, RAID and other mapped layouts remain unsupported. It never
creates or formats partitions. Initial deployment binds both filesystem UUIDs
and, for encryption, the outer LUKS UUID; later updates reuse that binding.
New Btrfs erase-disk installations create this volume and explicitly deploy
the preinstalled payload before generating GRUB. Existing users do not receive
the package automatically: Disk Snapshots Manager only suggests it. Installation
without a suitable volume, including Live image assembly, skips deployment.
The encrypted GRUB entry reads the existing machine credential from the unlocked
root into the RAM-only `/anduinos-unlock.key` cpio entry. The public recovery
volume never stores that credential. Recovery opens only the bound LUKS2
container, verifies its inner filesystem UUID and removes the incoming file before
starting the browser. If the credential is missing or rejected, the native text
prompt accepts the disk password or emergency recovery key; failed input can be retried
or the machine restarted. The mapping lives for the recovery session, while
individual actions still mount/unmount the filesystem themselves.

New encrypted Btrfs installations also bind the recovery volume UUID in their
EFI unlock stub. If the installed `grub.cfg` is missing, the native GRUB opens
its MOK-signed fallback recovery menu from `(memdisk)`, verifying and booting
Recovery's own kernel and initramfs on that volume rather than executing an
unsigned configfile from the public recovery partition. Existing three-argument
unlock stubs and plain installations keep their previous behavior; ext4 does
not gain snapshot recovery. The encrypted root must still be readable enough
to open its LUKS container. Missing machine credentials use the manual Recovery
prompt described above. Removing the RAM file does not claim to erase every
copy from physical memory.

## GRUB → Recovery Environment trust chain

At package build time, `build.py` generates `SHA256SUMS` covering `vmlinuz` and
`initrd.img`, fetches the pinned `anduinos-re-env` OpenPGP public key from
`https://esrp-sign.aiursoft.com`, signs `SHA256SUMS` into `SHA256SUMS.sig`
(detached binary SHA-256 OpenPGP signature) through `lib/esrp-sign.py` using
the CI runner's `ESRP_API_KEY`, `ESRP_SIGNING_KEY_ID`, and
`ESRP_SIGNING_KEY_PASSPHRASE` environment variables, and self-verifies the
signature with `gpgv`.

At deploy time, `deploy.py` verifies `SHA256SUMS.sig` against
`/usr/share/keyrings/anduinos-re-env.gpg` with `gpgv` and validates both
payload digests before staging and atomically switching `current`, leaving the
previous bootable signed image intact on any failure. On UEFI systems, both the
installed GRUB recovery entry and the MOK-signed fallback menu in
`anduinos-grub` call `anduinos_verify_recovery` (which runs `verify_detached`
against `(memdisk)/anduinos-recovery/re-signing-key.gpg` and `hashsum --hash
sha256 --check`) before loading `vmlinuz` and `initrd.img`. Any tampered
manifest, signature, kernel, or initramfs is rejected by GRUB before booting
into the recovery interface.

Build with `apkg build --all` (10.0.70 or newer), Cargo's two Linux GNU targets,
the corresponding GCC/G++ toolchains, CMake, Git, `cpio`, `gzip`, `kmod`,
`zstd`, `gpgv` and `binutils`.
Verified Ubuntu inputs supply the generic kernel and runtime; no target programs
or maintainer scripts execute during construction. The source-tree offline
engine is compiled into the image. LVGL draws directly through DRM/framebuffer
and reads Linux input devices; no desktop or display server is included. Rebuild and bump this package when updating
that engine. Input versions, hashes and copyright notices accompany the package.
ARM64 images also load the SC8280XP PCIe/USB PHY, controller and regulator
providers needed to reach NVMe storage and USB input on Windows Dev Kit 2023.
Their module dependencies alone do not describe the board's supplier topology.
The GRUB entry preserves `clk_ignore_unused`, `pd_ignore_unused` and
`arm64.nopauth` only when present in the target's GRUB kernel configuration;
other normal-system arguments are excluded. Firmware framebuffer operation,
USB input and system-disk discovery still require qualification on real hardware.
The pointer is the original Fluent-dark-cursors image from
[Fluent-icon-theme](https://github.com/vinceliuice/Fluent-icon-theme), under GPL-3.0.

Deployment checks the payload and unmounts the volume. Package updates refresh
the GRUB menu when a volume is configured. Updates stage and verify a complete
replacement before switching the directory selected by `current`. Retrying
an interrupted deployment removes unselected staging directories before checking
free space, retaining the selected image. If a terminated process leaves the
volume mounted, close its users, unmount it normally and run
`sudo dpkg --configure -a`; the deployment error lists the mount paths.
On configured systems, a brief boot
service records the recovery point available before a successful graphical
boot. The browser labels it **Last successful boot**; this is a checkpoint,
not an independent boot test of that snapshot. Recording neither creates a
snapshot nor runs `update-grub`. Removal removes the menu entry and retains
the recovery volume's files.
