# AnduinOS Driver Center

A focused GTK4/libadwaita application for inspecting, installing, and repairing
hardware drivers and updating device firmware. It replaces the only broadly useful part of
`software-properties-gtk` without inheriting Ubuntu's repository, update,
authentication, and release-upgrade user interfaces.

The responsive home page uses the **AnduinOS Glass Card v1.3 (Tier 2: Focus)**
design baseline (strictly official Libadwaita CSS variables, native
`Gtk.ListBox.navigation-sidebar` with three semantic groups — **Overview**,
**Hardware & Drivers**, and **Firmware & Security** — and full Zero-CSS
degradation parity). At the top of Home, a **System Health Spotlight** surfaces
the single most severe actionable issue across graphics, Secure Boot trust,
audio, printing, Xbox controller support, device firmware, Intel acceleration
packages, and (on Pro) Recovery Environment repair, with clickable jump chips
for any secondary pending items — and turns into a calm emerald-green **All
Systems Ready** banner when no actionable issue remains. Optional plaintext disk
encryption, Community-edition Pro features, BIOS-disabled Secure Boot (when
trust is healthy), paused print queues, and uninstalled Xbox drivers never block
the all-green state.

When AnduinOS Pro is activated on the system (`/etc/anduinos/license.json`
verified locally by `anduinos-about`), the Recovery Environment and
Disk Encryption pages are enabled automatically with no network calls required.
When unactivated, the last two Home cards show **Pro feature** and **Purchase
AnduinOS 2 Pro** (or **Activate AnduinOS 2 Pro**) and launch `aosver` (**About
AnduinOS**) to manage Pro licensing; Driver Center itself never presents an
in-app activation-code entry, and the Pro management pages remain hidden until
activated.

For internal qualification, launch `anduinos-driver-center --bypass-payment`.
This enables the existing recovery and encryption pages for that application
session. It uses a separate application instance from the community mode and
does not save an activation or change the default launcher. Recovery retains
its swap-shrinking preparation workflow, while unencrypted systems are directed
to reinstall for encryption. Unactivated mode does not run the recovery or
encryption storage probes. `--page recovery` and `--page encryption` require
either an active Pro license or `--bypass-payment`; otherwise they open Home.
It compares installed and candidate versions of the recommended graphics
driver, can refresh package information, and exposes the equivalent of
`ubuntu-drivers install` through the same restricted privileged helper used by
the individual hardware pages.

The firmware page uses the fwupd client API directly to list supported devices,
refresh enabled metadata sources, inspect available releases, install one or
all updates, report live progress and device requests, prompt for required
restarts, and show the daemon's update history. Firmware authorization and
signature verification remain owned by fwupd rather than the driver helper.

The Disk Encryption page reports encryption for the running system volume,
Home and active disk swap. It follows actual block-device relationships rather
than a particular mapper name, distinguishes zram from disk swap, and leaves
ambiguous or inaccessible storage metadata unknown. Opening the page does not
read keys, authenticate or change the disk. Plain installations remain valid;
this page does not convert existing installations. Snapshot recovery applies
to Btrfs; ext4 users are directed to Rescue Center on Live media.

Encrypted AnduinOS installations can change the disk password and replace the
emergency recovery key from this page. Administrator authentication is required. Normal credential changes use the
current disk password; a forgotten password can be reset with the emergency key. Save a replacement emergency recovery key outside the computer
before applying it. Earlier previews also require their original emergency recovery key
once to identify the three credential roles; ambiguous/custom layouts stay
unchanged. Human credentials keep the installer's Argon2id policy.

Credential roles and interrupted-change progress live in a small LUKS2 token,
so Btrfs rollback preserves the current credential policy. A new slot is tested
before its predecessor is retired. The internal startup key stays unchanged;
no GRUB/initrd regeneration is needed for these changes. External keyslot edits,
TPM/FIDO enrolment and general keyslot editing are outside this first version.

The Recovery Environment page checks AnduinOS Bootloader readiness first, then
the dedicated ext4 partition, the installed recovery package against the local
APT cache, and the generated GRUB menu entry. On UEFI systems, AnduinOS
Bootloader must be installed, signed, enrolled, and deployed through the Secure
Boot page before partition preparation, package installation, or boot menu
repair can run; both the UI and the privileged helper enforce this prerequisite.
Scanning does not refresh software sources or change the system. A fixed
read-only polkit probe checks boot information and repair eligibility. Non-green
checks show ordered repair steps. Explicitly confirmed repairs can prepare a
256 MiB recovery partition from an ordinary system-disk GPT swap partition of
at least 512 MiB, install or update the recovery package, or repair its boot
menu. Unsupported layouts explain why automatic preparation cannot continue.

Disk credential changes show a separate modal window with an indeterminate
progress bar while the helper verifies and updates credentials. This window
contains no credential input or helper output. Unencrypted installations show
that enabling encryption in place is not supported; a new installation using
the latest AnduinOS ISO is required.

The audio page reports the installed Intel SOF firmware and ALSA UCM packages,
deployed support files, loaded SOF modules, and active PCI audio drivers.
Missing AnduinOS audio support packages can be installed through the same
restricted polkit helper used for other driver operations.

The printing page reports CUPS service and startup health, configured and
paused queues, the default destination, and package versions grouped by their
roles in core printing, driverless IPP, network discovery, and optional
compatibility. Missing optional legacy or scanning packages are informational
rather than failures on a healthy driverless setup.

When components are missing, a single polkit-backed action installs a fixed
printing package allowlist. The printing availability switch can mask every
CUPS activation path, network discovery, and the static USB IPP service to
reduce attack surface without uninstalling packages; enabling it reverses the
masks and starts the normal printing units.

The unprivileged UI reads hardware state. Mutating operations go through a
fixed polkit helper which only accepts drivers reported by `ubuntu-drivers`,
the AnduinOS xpadneo package, and fixed audio, printing, Intel graphics, and recovery operations.

Hardware reported by `ubuntu-drivers devices` is classified by package family,
bus, and PCI class (graphics, camera ISP/bridge, wireless, Ethernet, DMI system
support, and generic hardware) rather than assuming every entry is a display
adapter. Non-PCI USB and ACPI entries inspect only their own sysfs `driver`
symlink, while DMI userspace OEM packages do not require a kernel driver or
Secure Boot MOK enrollment. Single-package non-NVIDIA devices render as clean
state cards (with `Install Driver`, `Update`, or `Repair & Reinstall` only when
actionable), and the privileged helper installs or reinstalls non-NVIDIA
allowlisted packages directly via APT (adding `linux-headers-$(uname -r)` and
running `dkms autoinstall` / `depmod` only for DKMS packages) because upstream
`ubuntu-drivers install <pkg>` ignores non-recommended packages.

## Intel graphics

Intel display devices are enumerated independently from `ubuntu-drivers` through
PCI sysfs. The Intel page supports both `i915` and `xe`; it shows PCI identity,
the bound kernel driver, kernel version, firmware evidence and diagnostic advice.
PSR, FBC, display C-states and Panel Replay can use the kernel default or be
disabled when the installed modules expose the corresponding parameter. These
are module-wide settings, not independent per-GPU switches. PSR controls are
shown for connected internal panels. A module parameter is policy, not proof
that the feature is active. Missing status or journal access remains unknown.

Opening the page does not authenticate or write files. The optional detailed
status action uses the existing restricted helper to read bounded, fixed Intel
debugfs status files and Intel GPU boot-log lines. It never mounts debugfs or
loads/unloads a graphics module. Export saves a local JSON report through the
user's file chooser; no upload is performed. Reports include only Intel-related
configuration and GPU evidence rather than the full journal or kernel command
line; custom Intel boot parameters and GPU logs should still be reviewed before
sharing.

Applying settings creates only this managed boot fragment:

```text
/etc/default/grub.d/99-anduinos-intel-graphics.cfg
```

The fragment appends fixed, validated parameters to `GRUB_CMDLINE_LINUX_DEFAULT`
and declares boot safety constraints (`ANDUINOS_BOOT_SAFETY_MIN_TIMEOUT=5` and
`ANDUINOS_BOOT_SAFETY_REQUIRE_MENU=true`, with a guarded shell fallback on any
system running Ubuntu upstream GRUB rather than `anduinos-grub`, including
legacy upgraded installations and Live media; see
[DEV_GUIDE.md](../DEV_GUIDE.md#dual-bootloader-compatibility-anduinos-grub-and-ubuntu-upstream-grub))
so the boot menu stays visible for at
least five seconds while retaining longer or indefinite timeouts. It does not replace `/etc/default/grub`, introduce
modprobe configuration, rebuild initramfs, or install third-party modules.
The existing `preempt=full` setting is retained. Other graphics overrides are
reported as conflicts instead of being overwritten. Capability validation
covers every installed boot kernel; a later kernel update may change support,
so hardware behavior still requires validation after kernel updates.

The privileged helper serializes its own operations, holds the standard dpkg
locks to exclude concurrent package updates, and keeps private backups in
`/var/lib/anduinos-driver-center/intel-graphics/`, generates and checks a candidate
GRUB configuration, and verifies that recovery entries omit the overrides before
replacing the boot configuration. A generation failure restores the previous
files. A pending marker identifies an interrupted transaction. Restoring defaults
removes only the managed fragment and regenerates GRUB; external settings remain.
Live sessions and unsupported boot configurations are rejected.

While graphics overrides are enabled, the existing recovery entries use
`systemd.unit=multi-user.target` with GRUB's recovery `nomodeset`. This provides
normal user console login rather than a `single` root shell: AnduinOS locks root
and does not ship friendly-recovery. An existing custom recovery command line
is reported as a conflict. Restoring defaults also removes this temporary
recovery configuration; no rescue service or authentication policy is changed.

If a changed setting prevents normal graphical startup, choose the recovery
entry under GRUB's advanced options, log in with your normal account, and run:

```sh
sudo /usr/libexec/anduinos-driver-center/driver-helper intel-reset
sudo reboot
```

Recovery must remain enabled. Selecting an older *normal* kernel entry does not bypass
`GRUB_CMDLINE_LINUX_DEFAULT`. No automatic desktop-health or reboot-loop daemon
is installed.

Driver switching uses paired `i915.force_probe` / `xe.force_probe` parameters,
never a global module blacklist. `VALIDATED_SWITCHES` is intentionally empty:
no real Intel hardware/kernel combination has been certified by this change.
Before adding an exact kernel/PCI-ID/target tuple, validate firmware availability
in the boot environment, Secure Boot, OpenGL/Vulkan, video acceleration,
internal/external displays, suspend/resume and the recovery path. PCI aliases
alone are not sufficient. Duplicate device IDs cannot be switched independently.
Restore display overrides before changing drivers; use the target driver's
settings after reboot. No additional MOK enrollment is needed merely to change
parameters of the existing signed distribution modules.

Packages tests use temporary directories and command doubles. Real GRUB
generation and normal/recovery/default boot coverage live in AnduinOS-2's
`intel-graphics-boot` acceptance suite. Its QEMU inventory is explicitly a fixture;
passing it does not certify Intel display behavior or authorize driver switching.

Secure Boot, MOK enrollment, DKMS signing health, repair operations, and the
trust panel are provided by `anduinos-secureboot-toolkit`. Driver Center is the
only Secure Boot configuration frontend; OOBE links to Driver Center. Prepare
the signed shim boot chain and enroll MOK before offering firmware activation.
Direct-GRUB boot and Setup Mode show an explicit warning. No APT reinstall is
performed and foreign EFI directories remain outside the repair boundary.

Under **Overview**, **About This Computer** shows a screenshot-friendly
hardware overview. The compact view contains the CPU, system-usable memory,
graphics, physical disk(s) backing `/`, displays, motherboard, and an estimated
system installation date. The date uses the birth time of `/`, displayed in
the local timezone and date format, without writing a marker or requiring root.
Cloning, snapshot recovery, or filesystem reuse can make it differ from the
actual installation date. If birth time is unavailable, the date is unknown;
modification time is never used as a fallback. Expand it
for all physical disks and their volumes, device drivers, firmware identity,
CPU details, and display mode information. The system and desktop section adds
the running GNOME Shell version, Mutter/Wayland or X11 session information,
GTK/Shell/icon themes, font and cursor settings, and installed package counts.
The dpkg count includes only installed packages; Flatpak counts applications
and runtimes across user and system installations, excluding auxiliary locale
and debug extensions, as in the default `flatpak list` output.

Current usage is a snapshot taken on each scan: uptime, memory (total minus
MemAvailable), Swap, and local filesystem usage. The filesystem rows distinguish
used space from space available to ordinary users and deduplicate Btrfs
subvolumes and bind mounts. Network mounts, pseudo filesystems, and snap loop
images are excluded. Refresh with **Scan again**. CPU maximum frequency is
formatted in GHz; display details distinguish built-in and external connectors
when the connection type is known. The AnduinOS logo is shown only
when the distribution identifies itself as AnduinOS in os-release (or, when
that identity is absent, lsb-release).

Opening, expanding, refreshing, and collapsing the page never require root.
An optional **Read memory specifications** button in the detailed view makes
at most one authentication attempt per window. Its separate read-only polkit
helper accepts no arguments and reads only SMBIOS memory-device records,
returning an allowlist of specifications without serial numbers or asset tags.
Cancellation leaves the other details usable. Like swapcontrol-gtk, the basic
memory capacity comes from `/proc/meminfo`; exact DIMM types and configured
speeds come from `dmidecode`. Unsupported or inaccessible fields remain
unavailable instead of being guessed. Disk capacities use decimal units;
memory uses binary units. Display sizes come from reported physical dimensions,
and refresh rates describe the current mode, not advertised maximum capabilities.

No fastfetch or inxi dependency is needed. Inventory uses procfs/sysfs,
`lscpu`, `lsblk`, `lspci`, GDK, and optional NVIDIA tooling. The overview omits
hostnames, usernames, IP/MAC addresses, and serial numbers.

## Development

```bash
PYTHONPATH=src python3 -m anduinos_driver_center
PYTHONPATH=src python3 -m anduinos_driver_center --page computer
PYTHONPATH=src python3 -m anduinos_driver_center --page intel-graphics
python3 -m unittest discover -s tests -v
```

GTK behavior tests can also run headlessly with `xvfb-run -a python3 -m unittest discover -s tests -v`.

A system-generated **emergency recovery key** unlocks the disk independently
of the disk password. Use the password normally and keep the emergency key
outside the computer. **Reset forgotten disk password** uses that key to set a
new password without requiring the forgotten password; it preserves the
emergency key and the internal startup credential. Administrator authorization
is still required. This does not reset the desktop account's login password.

For an unmarked initial encryption preview, emergency reset accepts only its
documented three-slot layout: emergency key in slot 1, machine key in slot 2,
password in the remaining slot 0. Both available credentials are tested and
must not unlock other slots. Extra slots, foreign tokens and ambiguous roles
are rejected rather than guessed. Normal password-authenticated adoption still
requires the original emergency key once.
