# AnduinOS Rescue Center

AnduinOS Rescue Center is a graphical recovery tool intended for the AnduinOS
Live environment. It discovers installed AnduinOS systems, presents both a
simple installation picker and an advanced disk/partition view, and performs
bounded offline repairs after re-validating the selected block device. The
picker presents each detected installation as a Glass Card. The recovery
workspace uses the AnduinOS Glass Card v1.3 (Focus) layout: a grouped sidebar
(System recovery, Files & access, Advanced) with a pinned target-system card
and inline system switcher, a two-column above-the-fold Home dashboard,
Boot Status Spotlight with diagnostic pills, Snapshots & restore (for a
compatible Btrfs layout), File browser, Password reset, Emergency terminal,
and System details.

The package may be installed on a normal system for development or to rescue a
different offline installation. It must never modify the installation backing
the currently running root filesystem.

## Safety model

- The GTK application is unprivileged.
- Fixed Polkit helpers own storage probing and repair operations. The ordinary
  helper requires administrator authentication. A separate passwordless Live
  entry point verifies the root-owned AnduinOS Live runtime contract before it
  delegates to the same narrow command dispatcher.
- Discovery mounts filesystems read-only with journal replay disabled where the
  filesystem provides such an option.
- Quick mode lists only installations positively identified by their
  `/etc/os-release` data.
- A partition path alone is never durable authorization. Mutating operations
  must re-probe stable device and filesystem identities immediately before use.
- Passwords are passed over standard input, never process arguments.
- File browsing is descriptor-confined; symlinks and special files are never
  followed into the Live system. Exports are limited to the calling user's Home
  and removable-media roots.
- System snapshots use the existing Disk Snapshots Manager deployment format.
  Offline restore replaces only `@root`, leaves `@home` untouched, and uses a
  small atomic transaction that resumes after interruption. A compatible
  pre-restore safety snapshot is enabled by default in the UI.
- Boot diagnosis statically checks the installed kernel/initrd pairs, GRUB
  configuration, EFI loader and an active matching firmware entry without
  writing to the disk. Only a real reboot can prove that the system boots.
  Guided repair is limited to an unmounted UEFI installation whose FAT EFI
  partition is named in its fstab and found on the selected disk. It uses the
  installer's vendor-only GRUB policy: no writes to other EFI vendors or
  EFI/BOOT. For the AnduinOS boot stack, it prepares the signed GRUB from
  trusted package inputs and verifies the final ESP images using the target's
  toolkit. Separate /boot, BIOS boot and cross-disk EFI arrangements are
  deliberately not guessed at. During repair the interface shows the current
  stage, an indeterminate activity bar, and expandable live command output;
  it does not invent a percentage for operations of unpredictable duration.
  For Btrfs installations, the selected `@root` subvolume is mounted directly
  as the chroot root, so GRUB can resolve the device containing `/boot/grub`.
  When UEFI Secure Boot is enabled on a target using the native AnduinOS GRUB,
  diagnosis also checks read-only whether the firmware MOK list trusts the
  target's existing public certificate (verified against the installed
  `grub*.efi` with `sbverify`). If firmware trust is absent (for example after
  a motherboard swap or BIOS reset), Rescue Center offers a narrow
  **Enroll boot certificate** action that queues the verified public `.der`
  certificate into UEFI NVRAM via `mokutil --import` (password `123456`,
  `--timeout -1`) without reading private keys, generating certificates, or
  writing to the target disk or EFI System Partition.
- The emergency terminal is an advanced Live-only root shell in the selected
  offline system. On the standard Btrfs layout, `@home` is mounted at `/home`
  for the terminal and unmounted on exit. On the standard ext4 layout, Home
  remains part of the mounted root filesystem. Custom separate Home partitions
  are not automatically mounted. Device identity is checked again, temporary
  chroot mounts are unmounted on exit (or a cleanup failure is reported), and a target
  directory symlink cannot redirect a mount onto the Live host. A root chroot
  shell is **not** a security sandbox. Each target terminal uses a dedicated
  Ptyxis process. Closing it starts a visible cleanup wait in Rescue Center;
  its root helper survives the terminal hangup to unmount the chroot. The UI
  verifies that the helper has exited and the target is unmounted before
  reporting success. Busy background processes produce an error, never a
  forced or lazy unmount. Close the terminal before closing Rescue Center;
  its owned LUKS mapping is released when Rescue Center closes. SIGKILL or a
  helper crash can still leave mounts; these are not reported as successful
  cleanup. The installer requires Rescue Center and its helpers to exit and
  retains its independent device/mount-namespace usage checks.
- The picker offers locked LUKS2 volumes without claiming to know the installed
  system. Enter the disk password or emergency recovery key to inspect the inner Btrfs or
  ext4 filesystem. Passwords use standard input; only mapping metadata is kept
  in the private Live runtime directory. Returning to the picker or closing the
  window closes mappings created by this window. Pre-existing user mappings are
  reused and left open. A busy mapping reports a cleanup failure instead of
  pretending to have closed. Abrupt process termination may leave an unlocked
  mapping until it is closed manually or the Live session is shut down.
- Encrypted boot repair supports the installer-created single-root layout with
  the native AnduinOS GRUB and intact crypttab, fstab and internal machine key.
  Diagnosis also tests that the internal key unlocks the selected LUKS container
  without changing its metadata. A missing or unusable key disables guided boot
  repair; this release does not recreate internal keys or change key slots.
  It rebuilds initrds, checks encryption modules and transient-key handoff, and
  preserves the graphical unlock and bound independent recovery entry. It never
  formats a LUKS volume, changes a key slot, or removes encryption. Ambiguous or
  unsupported mappings, inaccessible volumes and inconsistent encryption
  configuration require review. Package repair, missing kernel package payloads,
  damaged LUKS headers and password recovery are outside this release.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:../anduinos-secureboot-toolkit/src LANGUAGE=C \
  python3 -m unittest discover -s tests -v
```

The shared recovery engine also has a disposable real-Btrfs loopback test that
creates a recovery point, changes the system, restores it offline, and verifies
that Home data remains unchanged. `tests/test_app.py` also verifies Glass Card
v1.3 CSS compliance (official Libadwaita variables only, zero private selectors)
and the GTK4/AT-SPI widget role and accessible-name contract used by Live
end-to-end tests when a Wayland/X11 display is available.

## Localization

The English source and 28 translated locales provide 29 language choices. The
GTK interface, helper diagnostics, desktop launcher, Live shortcut, and Polkit
prompts are localized. When changing user-visible text, mark it with `_()` in
the interface or `tr()` in the helper, then regenerate and merge the catalog:

```bash
sh update-pot.sh
for po_file in po/*.po; do
  msgmerge --update --backup=none "$po_file" po/anduinos-rescue-center.pot
done
```

Review every new translation before release, especially instructions concerning
power, mounted filesystems, the selected disk, and changes to the offline
system. `compile-locales.sh` rejects untranslated/fuzzy entries and validates
format placeholders before compiling the catalogs. After translation, run
`render-desktop-locales.sh` to refresh the localized desktop-entry fields.

File export uses a private staging directory and never overwrites an existing destination. The destination filesystem must support Unix ownership and private directory permissions. For FAT/exFAT media, export to your Home directory first, then copy the rescued files to the media using Files.
