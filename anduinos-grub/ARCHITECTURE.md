# AnduinOS GRUB Boot Policy — Architecture

This document describes the architecture, configuration layers, invariants, and
lifecycle of AnduinOS's unified GRUB boot timeout and recovery policy. For EFI
image assembly, disk unlock, Recovery Environment verification, and build
acceptance, see [README.md](./README.md). For repository-wide packaging rules
when integrating with both bootloaders, see
[DEV_GUIDE.md](../DEV_GUIDE.md#dual-bootloader-compatibility-anduinos-grub-and-ubuntu-upstream-grub).

---

## Responsibilities and package boundaries

AnduinOS separates **policy resolution**, **user intent editing**, **declarative
safety constraints**, **OS entry discovery**, and **bootloader deployment**
across packages so boot timeout and recovery semantics have a single owner:

```text
anduinos-control-panel (GUI + boot-settings-helper)
  "Reads policy inspection, edits user intent, writes 99-anduinos-control-panel.cfg"
       │
       │  Writes ANDUINOS_BOOT_TIMEOUT_POLICY / GRUB_TIMEOUT / GRUB_GFXMODE / GRUB_DEFAULT
       │  (with standard GRUB_* fallback when anduinos_boot_policy.py is absent)
       ▼
anduinos-driver-center (Intel graphics experimental options)
  "Writes declarative safety constraints to 99-anduinos-intel-graphics.cfg"
       │
       │  ANDUINOS_BOOT_SAFETY_MIN_TIMEOUT=5
       │  ANDUINOS_BOOT_SAFETY_REQUIRE_MENU=true
       ▼
anduinos-grub (lib/boot_policy.py → /usr/lib/python3/dist-packages/anduinos_boot_policy.py)
  "Single authoritative policy resolver inside grub-mkconfig"
       │
       ├── 00_header       : cryptodisk check_writable + ANDUINOS_BOOT_POLICY markers
       ├── 30_os-prober    : neutralized adjust_timeout + cache-only entry replay
       ├── grub-mkconfig   : finalizes policy block from actual menu entries before grub-script-check
       └── postinst.sh     : live-host migrate-system + cache-only update-grub
```

| Package | Role in boot policy | Dependency rule |
| --- | --- | --- |
| `anduinos-grub` | Ships `/usr/lib/python3/dist-packages/anduinos_boot_policy.py`, patches `00_header`, `30_os-prober`, `grub-mkconfig`, and `/usr/share/grub/default/grub`, and runs `migrate-system` on live-host `postinst`. | Conflicts/Replaces/Provides Ubuntu GRUB packages (`grub2-common`, `grub-efi-*`, `grub-pc` on amd64). |
| `anduinos-control-panel` | Bundles a read/inspect copy of `boot_policy.py` (`anduinos_control_panel._boot_policy`) and edits `/etc/default/grub.d/99-anduinos-control-panel.cfg` through its Polkit helper `boot-settings-helper`. | Depends on `grub2-common` (never hard-depends on `anduinos-grub`), declares `Breaks: anduinos-grub (<< ...)`, and probes `/usr/lib/python3/dist-packages/anduinos_boot_policy.py` at runtime. |
| `anduinos-driver-center` | Emits declarative boot safety constraints in `/etc/default/grub.d/99-anduinos-intel-graphics.cfg` (with a guarded fallback for Ubuntu upstream GRUB). | Depends on `grub2-common`; never mutates `99-anduinos-control-panel.cfg`. |
| `anduinos-btrfs-snapshots-manager` | Refreshes GRUB menus during snapshot/rollback/package hooks with `ANDUINOS_OS_PROBER_CACHE_ONLY=1` so foreign partitions are neither mounted nor lost. | Works with both bootloaders. |
| `anduinos-installer-beta` | Generates `11_anduinos_display`, `42_anduinos_windows`, and `43_anduinos_linux` with timeout fallbacks wrapped in `if [ ! -f /usr/lib/python3/dist-packages/anduinos_boot_policy.py ]; then ... fi`. | Works with both bootloaders (including Live USB Ubuntu-GRUB installs). |
| `anduinos-secureboot-toolkit` | Signs and deploys `anduinos-grub` EFI binaries and manages switching between Ubuntu upstream GRUB and `anduinos-grub`. | Maintains the legacy GRUB companion package allowlist for clean switching. |

### Dual-bootloader coexistence

`anduinos-grub` is **never** the only bootloader present across AnduinOS
installations:

1. **New installs and opted-in hosts** run `anduinos-grub` and execute the
   centralized policy engine inside `grub-mkconfig`.
2. **Existing upgraded hosts** that have not switched in Secure Boot Status stay
   on Ubuntu upstream `grub2-common` + `grub-efi-*-signed` / `grub-pc`. Routine
   `apt upgrade` must succeed without forcing a bootloader swap; Control Panel
   detects the missing engine, reports `Externally managed` for GRUB-owned
   policy state, still writes safe standard `GRUB_TIMEOUT` / `GRUB_TIMEOUT_STYLE`
   fallbacks, and prompts UEFI users to migrate via Driver Center.
3. **Live / Installer USB media** intentionally boots Ubuntu's Microsoft-signed
   `shim-signed` + `grub-efi-*-signed` so Secure Boot machines can start before
   a local MOK key exists.

---

## Pure-function policy engine (`lib/boot_policy.py`)

`lib/boot_policy.py` is packaged into `anduinos-grub` as
`/usr/lib/python3/dist-packages/anduinos_boot_policy.py` and mirrored into
`anduinos-control-panel` so both sides evaluate identical parsing, capability,
and resolution rules.

Core invariants:

- **Deterministic, idempotent, offline, and daemon-free**: no background service
  and no mutable cache outside `/etc/default/grub*` and `/boot/grub/grub.cfg`.
- **Never executes shell or GRUB scripts**: configuration files and `grub.cfg`
  are parsed statically using `O_NOFOLLOW`, regular-file checks, and size caps
  (`256 KiB` for config drop-ins, `16 MiB` for `grub.cfg`).
- **Entry-driven OS classification**: single-OS vs. multi-OS is determined
  strictly from actually generated GRUB entries in the assembled configuration,
  not from guesswork or stale flags.

### Five-dimensional capability model (`BootCapabilities`)

Capabilities are modeled explicitly rather than conflated:

| Capability | Values | How probed |
| --- | --- | --- |
| `persistent_environment` | `available` / `unavailable` / `unknown` | `grub-probe --target=fs` and `--target=abstraction` on `--grubdir`. Marked `unavailable` when filesystem is in `READONLY_FILESYSTEMS` (`btrfs`, `cpiofs`, `newc`, `odc`, `romfs`, `squash4`, `tarfs`, `zfs`) or abstraction is in `READONLY_ABSTRACTIONS` (`cryptodisk`, `diskfilter`, `lvm`). |
| `boot_failure_detection` | `available` / `unavailable` / `unknown` | Tracks whether GRUB can safely write `recordfail=1` to `grubenv` at boot (matches `persistent_environment`). |
| `one_shot_boot` | `available` / `unavailable` / `unknown` | Tracks whether GRUB `grubenv` supports `saved_entry` / `next_entry` writes (matches `persistent_environment`). |
| `reboot_to_firmware` | `available` / `unavailable` / `unknown` | `busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanRebootToFirmwareSetup` (`yes` or `challenge` → `available`; `no` or `na` → `unavailable`). |
| `reboot_to_boot_menu` | `available` / `unavailable` / `unknown` | Same `systemd-logind` query for `CanRebootToBootLoaderMenu`. |

Note: `finalize-grub-cfg` runs with `query_logind=False` so `grub-mkconfig`
stays fully offline and never blocks on D-Bus during upgrades or chroot/offline
generation.

### Three-state boot failure model (`BootFailureState`)

`detect_boot_failure_state()` separates healthy boots from unsupported storage:

| State | Condition | Meaning |
| --- | --- | --- |
| `healthy` | `boot_failure_detection == available`, `grubenv` exists and `grub-editenv list` succeeds without `recordfail=1`. | Previous startup completed normally. |
| `failed` | `boot_failure_detection == available` and `grub-editenv list` contains `recordfail=1`. | Previous startup was interrupted; next boot enters recovery timeout. |
| `unknown` | `boot_failure_detection != available` (e.g. Btrfs, LUKS2, LVM), `grubenv` missing, or `grub-editenv` fails. | Cannot prove failure; do **not** treat storage limitations as a boot failure. |

### Requested vs. Applied vs. Effective state

The inspector (`inspect_system()`) keeps three concepts separate so Control
Panel never lies about what GRUB will actually do:

1. **Requested (`RequestedBootPolicy`)**: parsed from `/etc/default/grub` and
   `/etc/default/grub.d/*.cfg` (`automatic`, `explicit`, `indefinite`,
   `legacy-pending`, or `custom-unsupported`), plus `SafetyConstraints`.
2. **Applied (`grub.cfg` analysis)**: verifies the generated `/boot/grub/grub.cfg`
   has valid `grub-mkconfig` structure, contains the `### BEGIN ANDUINOS_BOOT_POLICY ###`
   metadata block, has no unguarded timeout mutations in external `/etc/grub.d/*`
   sections, and matches the expected normal policy values.
3. **Effective (`EffectiveBootPolicy` + `grub_cfg_status`)**:
   - `synced`: disk config and `/boot/grub/grub.cfg` agree; reports exact
     `predicted_timeout` and `menu_visibility`.
   - `stale`: `/etc/default/grub*` changed on disk without running `update-grub`;
     clears predicted values (`unknown`) instead of guessing.
   - `externally_managed`: missing policy block (e.g. Ubuntu upstream GRUB),
     unsupported shell syntax or legacy knobs (`GRUB_HIDDEN_TIMEOUT`,
     `GRUB_BUTTON_CMOS_ADDRESS`), or unguarded external timeout sections; sets
     `externally_managed=true` and `menu_visibility=unknown`.
   - `unreadable`: `/boot/grub/grub.cfg` missing, unreadable, or outside limits.

### Resolution priority matrix (`resolve()`)

`resolve()` evaluates inputs in strict descending priority:

| Priority | Condition | Resulting timeout | Menu visibility | Notes |
| --- | --- | --- | --- | --- |
| 0 | `requested.mode == custom-unsupported` | `None` (preserved verbatim) | `unknown` | Marked `externally_managed=true`; original upstream `make_timeout` output is preserved. |
| 1 | `boot_state == failed` (`recordfail=1` at runtime) | `failure_timeout` (default `30s`) | `visible` (`menu`) | Enforced dynamically in `grub.cfg` via `if [ "${recordfail}" = 1 ]`. Recovery timeout is normalized to `-1` or `>= 1` (`0` is rejected and normalized to `30`). |
| 2 | Declarative `SafetyConstraints` (`min_timeout`, `require_menu`) | `max(normal_timeout, min_timeout)` when `normal_timeout >= 0` | `visible` (`menu`) | **Never shortens `INDEFINITE` (`-1`)**. Sets `safety_constrained=true` only when it actually raises the timeout or forces menu visibility. |
| 3 | User explicit choice (`explicit` or `indefinite`) | `seconds` (`>= 0`) or `-1` | `hidden` if `0` or `hidden`; otherwise `visible` | Explicit `0` emits `timeout_style=menu` + `timeout=0` (see UEFI trap below) and reports `menu_visibility=hidden`. |
| 4 | `legacy-pending` (upgraded ambiguous legacy `0s`) | `ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT` (fallback: `10s` multi-OS, `0s` single-OS) | Preserves pre-upgrade behavior | Keeps pre-upgrade behavior until user explicitly confirms a policy in Control Panel. |
| 5a | `automatic` + multiple OSes detected | `10s` | `visible` (`menu`) | Detected from `30_os-prober`, `42_anduinos_windows`, `43_anduinos_linux`, or OS-tagged custom entries. |
| 5b | `automatic` + single OS + `boot_failure_detection == available` | `3s` | `hidden` | Standard ext4 `/boot/grub`: fast hidden startup; `Esc`/`Shift` opens menu, `recordfail=1` opens `30s` recovery menu. |
| 5c | `automatic` + single OS + `boot_failure_detection != available` | `3s` | `visible` (`menu`) | Btrfs / LUKS2 / LVM: avoids silent 30s penalty while keeping kernels, recovery mode, and snapshots reachable without `grubenv` writes. |

### Operating system classification

A generated entry counts as a foreign OS (`is_foreign_os=True`) only when it is
in `FOREIGN_OS_SECTIONS` (`30_os-prober`, `42_anduinos_windows`,
`43_anduinos_linux`) or in a custom `/etc/grub.d/*` section explicitly tagged
with `--class` in `{os, windows, macosx, hurd, bsd}` or an `osprober-*` ID
(excluding `UEFI Firmware` and snapshot entries).

Sections in `LOCAL_ONLY_SECTIONS` (`10_linux`, `10_linux_zfs`,
`11_anduinos_display`, `20_linux_xen`, `20_memtest86+`, `30_uefi-firmware`,
`41_anduinos_btrfs_snapshots_manager`, `42_anduinos_recovery`, etc.) never count
as another operating system. Selectable default entries for Control Panel are
restricted to validated top-level entries from `10_linux`, `30_os-prober`,
`42_anduinos_windows`, and `43_anduinos_linux`.

---

## Configuration layers and environment variable contract

Files are read in strict `grub-mkconfig` order — `/etc/default/grub` followed by
lexicographically sorted `/etc/default/grub.d/*.cfg`:

```text
⑤  Custom /etc/grub.d/* or later /etc/default/grub.d/99-local-*.cfg
      ↑  (unmanaged timeout scripts or shell logic → Externally managed)
④  /etc/default/grub.d/99-anduinos-control-panel.cfg
      ↑  user intent written by Control Panel (automatic / explicit / indefinite + display + default)
③  /etc/default/grub.d/99-anduinos-intel-graphics.cfg
      ↑  declarative safety constraints written by Driver Center (min 5s, require menu)
②  /etc/default/grub
      ↑  factory template: ANDUINOS_BOOT_TIMEOUT_POLICY=automatic (stock Ubuntu 0/hidden baseline also maps to automatic)
①  anduinos_boot_policy.py (finalize-grub-cfg)
         resolves final ### BEGIN ANDUINOS_BOOT_POLICY ### block inside 00_header
```

### Complete variable reference

| Variable | Owner / File | Values | Semantics |
| --- | --- | --- | --- |
| `ANDUINOS_BOOT_TIMEOUT_POLICY` | `/etc/default/grub`, `99-anduinos-control-panel.cfg` | `automatic` \| `explicit` \| `indefinite` \| `legacy-pending` | Declares normal-boot timeout intent. In `/etc/default/grub`, if an administrator manually adds `GRUB_TIMEOUT=...` anywhere in the same file, that explicit value overrides the template `automatic` baseline. |
| `ANDUINOS_BOOT_LEGACY_EFFECTIVE_TIMEOUT` | `99-anduinos-control-panel.cfg` (written by `migrate-system`) | integer `>= 0` | Preserves the pre-upgrade effective timeout (`10`, `5`, or `0`) when `ANDUINOS_BOOT_TIMEOUT_POLICY=legacy-pending`. |
| `ANDUINOS_BOOT_LEGACY_EFFECTIVE_STYLE` | `99-anduinos-control-panel.cfg` (written by `migrate-system`) | `menu` \| `hidden` | Preserves the pre-upgrade menu style during `legacy-pending`. |
| `ANDUINOS_BOOT_SAFETY_MIN_TIMEOUT` | `99-anduinos-intel-graphics.cfg` (or any drop-in) | integer `>= 0` | Minimum normal-boot timeout floor (multiple drop-ins take the maximum). Never shortens `-1`. |
| `ANDUINOS_BOOT_SAFETY_REQUIRE_MENU` | `99-anduinos-intel-graphics.cfg` (or any drop-in) | `true`/`1`/`yes` \| `false`/`0`/`no` | Forces `timeout_style=menu` when true. |
| `ANDUINOS_OS_PROBER_CACHE_ONLY` | Caller env (`postinst.sh`, `anduinos-btrfs-snapshots-manager`) | `1` | Tells `30_os-prober` to replay cached `30_os-prober` entries from `ANDUINOS_PREVIOUS_GRUB_CFG` via `replay-cached-os-prober` without running `os-prober` or mounting foreign partitions. Also auto-enabled if `os-prober` on `PATH` is shadowed by a non-`/usr/bin/os-prober` shim (such as `no-os-prober`). |
| `ANDUINOS_PREVIOUS_GRUB_CFG` | Exported by patched `grub-mkconfig` | path (default `${grub_cfg}` or `/boot/grub/grub.cfg`) | Source file for cache-only `30_os-prober` replay and `GRUB_DISABLE_OS_PROBER=auto` checks. |
| `ANDUINOS_GRUBDIR` | Optional env override | directory path | Overrides the directory passed to `finalize-grub-cfg --grubdir`. Defaults to `$(dirname "${grub_cfg}")` when `-o` is given, else `/boot/grub`. |
| `GRUB_TIMEOUT` | `/etc/default/grub*` | `-1` or integer `>= 0` | Standard GRUB timeout. Setting `-1` maps to `indefinite`; `>= 0` maps to `explicit`. On Ubuntu upstream GRUB without the policy engine, `boot-settings-helper` emits standard `GRUB_TIMEOUT` / `GRUB_TIMEOUT_STYLE` lines before `ANDUINOS_BOOT_TIMEOUT_POLICY=automatic` so upstream `update-grub` still gets sensible values. |
| `GRUB_TIMEOUT_STYLE` | `/etc/default/grub*` | `menu` \| `hidden` \| `countdown` | Explicit menu style when set by an admin or Control Panel. |
| `GRUB_RECORDFAIL_TIMEOUT` | `/etc/default/grub*` | `-1` or integer `>= 1` | Recovery timeout used only when `recordfail=1`. `0` is ignored and normalized to `30`. Control Panel never writes `GRUB_RECORDFAIL_TIMEOUT=0`. |
| `GRUB_DEFAULT` | `/etc/default/grub`, `99-anduinos-control-panel.cfg` | entry ID, title, index, or `saved` | Default boot entry; parsed independently of timeout policy. |
| `GRUB_HIDDEN_TIMEOUT`, `GRUB_BUTTON_CMOS_ADDRESS` | Local admin config | non-empty | Intentionally unsupported legacy hardware/Ubuntu knobs; non-empty values switch `read_config_inputs()` to `custom-unsupported` so `finalize-grub-cfg` preserves upstream output untouched. |

---

## Build-time patches (`patch-boot-policy.py`) and `grub-mkconfig` flow

At package build time, `anduinos-grub/patch-boot-policy.py` applies exact
single-match patches to four files extracted from Ubuntu's `grub2-common`
payload (failing the build immediately if upstream scripts drift):

1. **`etc/grub.d/00_header`**:
   - Adds `cryptodisk` alongside `diskfilter | lvm` in `check_writable` so GRUB
     never emits `save_env recordfail` on read-only LUKS volumes.
   - Removes Ubuntu's unconditional `if [ "$recordfail_broken" = 1 ]; then ... set timeout=30`
     EFI override and wraps `make_timeout` inside
     `### BEGIN ANDUINOS_BOOT_POLICY ###` / `### END ANDUINOS_BOOT_POLICY ###`
     (leaving the `GRUB_BUTTON_CMOS_ADDRESS` branch untouched).
2. **`etc/grub.d/30_os-prober`**:
   - Neutralizes `adjust_timeout()` (which previously overwrote `timeout=0` to
     `timeout=10`) so `30_os-prober` only emits foreign OS entries.
   - Adds cache-only replay (`ANDUINOS_OS_PROBER_CACHE_ONLY=1` or shadowed
     `os-prober` binary on `PATH`) calling
     `python3 -m anduinos_boot_policy replay-cached-os-prober`.
3. **`usr/sbin/grub-mkconfig`**:
   - Captures `ANDUINOS_PREVIOUS_GRUB_CFG` before overwriting.
   - Creates the staging buffer (`${grub_cfg}.new` or `mktemp`) **under `umask 077`**.
   - Runs all `/etc/grub.d/*` generators into the staging buffer.
   - Derives `anduinos_grubdir` from `ANDUINOS_GRUBDIR` → `$(dirname "${grub_cfg}")` → `/boot/grub`.
   - Calls `python3 -m anduinos_boot_policy finalize-grub-cfg "${anduinos_cfg_buf}" --sysconfdir "${sysconfdir}" --grubdir "${anduinos_grubdir}" --grub-probe "${grub_probe}"`.
   - Validates the finalized file with `grub-script-check`, preserves permissions
     via `chmod --reference="${grub_cfg}"` when replacing an existing regular
     file, and installs it atomically with `mv -f` (or `umask 077` stream copy
     when `${grub_cfg}` is a symlink).
4. **`usr/share/grub/default/grub`**:
   - Replaces Ubuntu's `GRUB_TIMEOUT_STYLE=hidden` + `GRUB_TIMEOUT=0` template
     with `ANDUINOS_BOOT_TIMEOUT_POLICY=automatic`.

---

## Iron rules and upstream traps

### 1. Why explicit `0 seconds` emits `timeout_style=menu` (Ubuntu `normal.mod` trap)

Ubuntu patches GRUB's `normal.mod` (`grub_show_menu`) so that whenever
`timeout_style` is `hidden` or `countdown` and `timeout == 0` on a terminal
without `getkeystatus` (standard UEFI console and serial terminals), GRUB
silently overrides `timeout` to **`3` seconds** in C before booting.

Conversely, when `timeout_style=menu` and `timeout=0`, GNU GRUB hits its native
early return in `grub_show_menu`:

```c
if (timeout == 0) {
  *auto_boot = 1;
  return default_entry;
}
```

This returns **before drawing the menu**, achieving genuine `0.00s` instant boot
with zero menu flash while still reporting `menu_visibility=hidden` in the
policy model. Never change `explicit 0s` back to `timeout_style=hidden`.

### 2. `/boot/grub/grub.cfg` must stay mode `0600`

Upstream `grub-mkconfig` creates `${grub_cfg}.new` under `umask 077` so
superusers/password hashes or menu internals in `grub.cfg` are never
world-readable. In the patched `grub-mkconfig`, `: > "${anduinos_cfg_buf}"` is
explicitly created inside `umask 077` before the subshell writes to it, and
`finalize-grub-cfg` preserves `stat.S_IMODE(cfg_path)` (defaulting to `0o600`)
when atomically replacing the buffer. Never replace this with a default-umask
redirect that creates a `0644` file on fresh installs.

### 3. Never source `/etc/default/grub*` in Python

`read_config_inputs()` parses literal assignments without invoking `/bin/sh`.
Any unrecognized shell syntax touching timeout variables (other than the exact
recognized Driver Center fallback blocks) flips the policy mode to
`custom-unsupported` (`externally_managed`), causing `finalize-grub-cfg` to
preserve upstream `make_timeout` output untouched rather than guessing or
executing arbitrary admin scripts.

### 4. Guard `postinst.sh` with `in_virtual_build_root`

During ISO image construction (`chroot` or container builds), `/boot/grub` may
not be backed by a real target filesystem and installer scripts may not belong
to a live host. `anduinos-grub/scripts/postinst.sh` skips `migrate-system` and
`update-grub` whenever `systemd-detect-virt --chroot` or `--container` returns
true, and also requires `grub-probe --target=device /boot/grub` to succeed
before running `ANDUINOS_OS_PROBER_CACHE_ONLY=1 /usr/sbin/update-grub`.

### 5. Keep `migrate-system` reversible across bootloader switches

When `anduinos-grub` is installed on an upgraded system, `migrate-system` does
three idempotent steps in order:

1. **Migrate `99-anduinos-control-panel.cfg` first** (before touching
   `/etc/grub.d/11_anduinos_display`, `42_anduinos_windows`, `43_anduinos_linux`),
   so legacy `GRUB_TIMEOUT=0` captures the host's actual pre-upgrade effective
   timing (`10s` multi-OS, `5s` legacy Intel display compatibility, or `0s`
   otherwise) as `ANDUINOS_BOOT_TIMEOUT_POLICY=legacy-pending`. Custom
   `GRUB_RECORDFAIL_TIMEOUT` values are preserved only when they differed from
   the old coupled `GRUB_TIMEOUT`.
2. **Migrate `99-anduinos-intel-graphics.cfg`** from legacy `case "$GRUB_TIMEOUT"`
   mutation to `ANDUINOS_BOOT_SAFETY_MIN_TIMEOUT=5` +
   `ANDUINOS_BOOT_SAFETY_REQUIRE_MENU=true` with a guarded fallback block for
   Ubuntu upstream GRUB.
3. **Wrap (never delete) legacy timeout overrides** in `11_anduinos_display`,
   `42_anduinos_windows`, and `43_anduinos_linux` behind
   `if [ ! -f /usr/lib/python3/dist-packages/anduinos_boot_policy.py ]; then ... fi`.
   If the user later rolls back to Ubuntu upstream GRUB, the module disappears
   and the legacy dual-boot/display timeout fallbacks automatically reactivate.

### 6. Never couple `GRUB_RECORDFAIL_TIMEOUT` to normal timeout

Explicit `0 seconds` is a normal-boot preference only. `boot-settings-helper`
never writes `GRUB_RECORDFAIL_TIMEOUT=0`, and `_normalize_recordfail_timeout()`
always normalizes `0` (or invalid values) back to `30` seconds so interrupted
boots on ext4 retain a recovery window.

---

## CLI, Control Panel helper, and lifecycle

### Command-line interface (`anduinos_boot_policy`)

| Subcommand | Caller | Purpose |
| --- | --- | --- |
| `python3 -m anduinos_boot_policy inspect [--root /] [--no-logind]` | Admins, Control Panel helper, diagnostics | Prints full JSON report (`grub_cfg_status`, `requested`, `safety_constraints`, `capabilities`, `boot_state`, `effective`, `external_timeout_sections`, `selectable_entries`, `current_default_id`). |
| `python3 -m anduinos_boot_policy finalize-grub-cfg <buf> --sysconfdir <dir> --grubdir <dir> --grub-probe <bin>` | Patched `grub-mkconfig` | Replaces the `00_header` policy marker block in place based on all generated entries and backing-device capabilities. |
| `python3 -m anduinos_boot_policy replay-cached-os-prober [grub.cfg]` | Patched `30_os-prober` | Re-emits the previous `30_os-prober` menu section (stripped of any legacy `adjust_timeout` lines) without probing disks. |
| `python3 -m anduinos_boot_policy migrate-system [--root /]` | `anduinos-grub` `postinst.sh` | Idempotently migrates legacy Control Panel, Driver Center, and installer scripts. |

### Control Panel helper (`boot-settings-helper`)

- Privileged actions (`list-systems`, `set-settings`, and legacy `set-timeout`)
  execute behind Polkit (`com.anduinos.ControlPanel.manage-boot-settings`).
- Writes `/etc/default/grub.d/99-anduinos-control-panel.cfg` atomically
  (`mkstemp` + `fchmod 0644` + `fsync` + `os.replace`) and runs
  `/usr/sbin/update-grub`; if `update-grub` fails (or fails to retain a
  requested `default_id`), it restores the previous configuration file (and
  regenerates `grub.cfg` when rolling back a `default_id` change) so a broken
  configuration is not left behind.
- Preserves unrelated administrator lines verbatim, supports UTF-8 menu titles
  (such as `43_anduinos_linux` entries containing `—`), and accepts timeout
  policies `automatic`, `indefinite`, `unchanged`, or integer `0..300`.
- When `/usr/lib/python3/dist-packages/anduinos_boot_policy.py` is absent
  (Ubuntu upstream GRUB), `automatic` resolves standard `GRUB_TIMEOUT_STYLE` and
  `GRUB_TIMEOUT` fallback lines using the bundled `_boot_policy` copy before
  emitting `ANDUINOS_BOOT_TIMEOUT_POLICY=automatic`.

### Removal and switching

- **Removing `anduinos-control-panel`** leaves
  `/etc/default/grub.d/99-anduinos-control-panel.cfg` intact; deleting that file
  and running `sudo update-grub` returns the machine to `/etc/default/grub`
  defaults (`Automatic`).
- **Switching from Ubuntu upstream GRUB to `anduinos-grub`** runs
  `migrate-system` and `ANDUINOS_OS_PROBER_CACHE_ONLY=1 update-grub` in
  `postinst`, immediately activating unified policy while keeping pre-upgrade
  ambiguous `0s` behavior safe under `legacy-pending`.
- **Switching back to Ubuntu upstream GRUB** removes
  `/usr/lib/python3/dist-packages/anduinos_boot_policy.py`, automatically
  re-enabling the guarded fallbacks in `99-anduinos-intel-graphics.cfg`,
  `11_anduinos_display`, `42_anduinos_windows`, `43_anduinos_linux`, and
  `boot-settings-helper`.

---

## Verification

Unit and integration tests for the policy engine, `patch-boot-policy.py`,
Control Panel helper, Driver Center safety drop-ins, Btrfs snapshots cache-only
hooks, and installer guards live across:

- `anduinos-grub/tests/test_boot_policy.py`
- `anduinos-control-panel/tests/test_boot_helper.py`, `test_boot_systems.py`, `test_model.py`
- `anduinos-driver-center/tests/test_intel_graphics.py`
- `anduinos-btrfs-snapshots-manager/tests/test_local_policy.py`
- `anduinos-installer-beta/tests/test_other_systems.py`, `test_linux_systems.py`, `test_display_compatibility.py`

Run locally from the repository root:

```sh
python3 -m unittest anduinos-grub/tests/test_boot_policy.py
apkg lint --path anduinos-grub
```
