<a name="anduinos-packages"></a>
# Aiursoft AnduinOS Packages

[![GPL licensed](https://img.shields.io/badge/license-GPLv3-blue.svg)](https://github.com/AiursoftWeb/AnduinOS-Packages/blob/master/LICENSE)
[![Website](https://img.shields.io/website?url=https%3A%2F%2Fwww.anduinos.com%2F)](https://www.anduinos.com/)
[![Documentation](https://img.shields.io/badge/docs-docs.anduinos.com-0d6efd)](https://docs.anduinos.com/)
[![APKG Toolchain](https://img.shields.io/badge/toolchain-APKG-2b3137)](https://github.com/AiursoftWeb/Apkg)
[![Discord](https://img.shields.io/badge/Discord-Join-5865F2)](https://discord.gg/YGBzvmyBrR)

Declarative Debian package sources (`.aosproj`) for AnduinOS 2, built for `amd64` and `arm64` with [APKG](https://github.com/AiursoftWeb/Apkg).

## Overview

### What is AnduinOS Packages?

AnduinOS 2 deliberately separates operating-system engineering into three open-source repositories: **[AnduinOS-Packages](https://github.com/AiursoftWeb/AnduinOS-Packages)** (this repository — the declarative `.deb` package sources published to `packages.anduinos.com`), **[AnduinOS-2](https://github.com/AiursoftWeb/AnduinOS-2)** (the declarative ISO assembler and QEMU acceptance harness that consumes those published packages), and **[APKG](https://github.com/AiursoftWeb/Apkg)** (the open-source MSBuild-based Debian packaging SDK, CLI, and signed APT repository server).

Rather than patching a live root filesystem with ad-hoc chroot scripts during ISO generation, every AnduinOS capability—from bootloader signing and offline snapshot recovery to memory scheduling, desktop tooling, and upstream package overrides—is packaged as an independently versioned, linted, and tested Debian package with explicit `Depends`, `Provides`, `Conflicts`, and `Replaces` contracts. Existing installations therefore receive system improvements through ordinary `apt` transactions, and contributors can build and unit-test individual subsystems in isolation without rebuilding an ISO.

### Architectural subsystems

The repository contains 90+ modular `.aosproj` package projects organized across five primary layers:

| Subsystem | Representative packages | Responsibility |
| --- | --- | --- |
| **Boot, signing & offline recovery** | `anduinos-grub`, `anduinos-shim-signed`, `anduinos-secureboot-toolkit`, `anduinos-boot-tools`, `anduinos-recovery-env` | Pure Dracut initramfs integration, AnduinOS-maintained GRUB with Btrfs/LUKS2/Argon2 support, unified machine-local MOK signing (GRUB + DKMS), and the independent 256 MiB offline recovery system (Rust engine + C/LVGL UI). |
| **Installer & storage** | `anduinos-installer-beta`, `anduinos-btrfs-snapshots-manager`, `anduinos-rescue-center`, `anduinos-live-layers` | Native GTK4 fixed-plan installer, Btrfs subvolume and pre-DPKG snapshot lifecycle management, per-file history recovery, and Factory Reset baselines. |
| **Resource & kernel policy** | `anduinos-swap-config`, `anduinos-swapcontrol-gtk`, `anduinos-uresourced`, `anduinos-kernel-parameters`, `anduinos-system-tweaks` | Zram-first layered Swap, cgroups v2 desktop resource protection (`uresourced`) + scoped `systemd-oomd`, `preempt=full`, TCP BBR, unprivileged user-namespace AppArmor compatibility, and raised inotify limits. |
| **Packaging & upstream overrides** | `anduinos-no-snapd`, `firefox-anduinos`, `anduinos-apt-config`, `base-files`, `firmware-sof-anduinos`, `alsa-ucm-conf-anduinos` | Default Snap blocking with explicit opt-out, native Mozilla Firefox `.deb`, signed APT/`unattended-upgrades` policy, OS identity with no-op `50-motd-news`, and updated audio/firmware packages. |
| **Desktop applications & session** | `anduinos-control-panel`, `anduinos-driver-center`, `anduinos-oobe`, `anduinos-appearance`, `anduinos-yubikey-manager`, `anduinos-gnome-extensions` | First-party GTK administration utilities, Wayland GNOME session defaults, themes, and curated GNOME Shell extensions. |

For the user- and administrator-facing behavioral specification of how these packages differ from stock Ubuntu, see [Differences from Ubuntu](https://docs.anduinos.com/Differences-From-Ubuntu.html).

## Installation

To consume the operating system packages, follow the existing [AnduinOS installation and package documentation](https://docs.anduinos.com/). The conversion procedure in Usage makes system-wide package changes; read its suite check and complete command before using it.

For source development, install the .NET SDK required by the chosen `Aiursoft.Apkg.Sdk` and the [APKG CLI](https://github.com/AiursoftWeb/Apkg#cli), then work in a clone of this repository. Native package build prerequisites depend on each package's `.aosproj` and helper scripts; installing the CLI alone does not provide every native build tool. Follow [DEV_GUIDE.md](DEV_GUIDE.md) and [CONTRIBUTING.md](CONTRIBUTING.md) for the existing package workflow.

## Usage

The package layout, replacement contracts and maintenance procedures below describe the actual payload and upgrade behavior. Read them before changing packages or converting an existing Ubuntu machine.

### Directory Naming Convention

Each package directory follows a strict naming convention. **There is only one
`.gitignore`** — the one at the repository root. No per-package `.gitignore`
files.

| Directory | Purpose | Git | Examples |
|-----------|---------|-----|----------|
| `assets/` | Static files packaged **as-is** into the `.deb` (configs, images, scripts, templates, GNOME extension code). Referenced by `<IncludeFile>` and `<IncludeFolder>` in `.aosproj`. | ✅ **Tracked** | `os-release`, wallpapers, `.gschema.override`, Lua/JS extension code, MOTD scripts |
| `scripts/` | Debian **maintainer scripts** — `preinst.sh`, `postinst.sh`, `prerm.sh`, `postrm.sh`. Referenced by `<PreInstallScript>`, `<PostRemoveScript>`, etc. | ✅ **Tracked** | `scripts/postinst.sh` |
| `src/` | **Source code that gets compiled** before packaging (C, Rust, etc.). Build scripts read from `src/`, compile, and output to `deploy/` or `obj/`. | ✅ **Tracked** | `src/main.c`, `src/lib.rs` |
| `dconf/` | GNOME **dconf default databases** — installed under `/etc/dconf/db/`. | ✅ **Tracked** | `dconf/anduinos.d/` |
| `data/` | Application runtime **data** files (not compiled, not config). | ✅ **Tracked** | UI layouts, locale data |
| `resources/` | UI **resource** files (GtkBuilder `.ui`, `.gresource.xml`). | ✅ **Tracked** | `resources/window.ui` |
| `po/` | **Gettext translations** (`.po` / `.pot` files). | ✅ **Tracked** | `po/zh_CN.po` |
| `locale/` | **Locale data** used at build time. | ✅ **Tracked** | `locale/zh_CN/` |
| `deploy/` | **Build artifact staging**. Generated by build scripts; feeds the APKG packager. | ❌ **Gitignored** | Compiled binaries, processed assets |
| `bin/` | **.NET / MSBuild** binary output. | ❌ **Gitignored** | `.dll`, `.exe` |
| `obj/` | **Intermediate build objects** (MSBuild, C, Rust). | ❌ **Gitignored** | `.o`, `.obj` |
| `target/` | **Rust / Cargo** build output. | ❌ **Gitignored** | `target/release/` |
| `__pycache__/` | **Python** bytecode cache. | ❌ **Gitignored** | `.pyc` |

#### Why `deploy/` is gitignored

The APKG build pipeline uses `deploy/` as a **staging area** — build scripts
copy compiled output there, and the SDK reads it to assemble the `.deb`.
Committing `deploy/` would mix build artifacts with source control.

For files that go into the package **without compilation** (the majority of
AnduinOS packages), use `assets/` instead.

### Package conflicts

The following AnduinOS packages explicitly replace or conflict with
Ubuntu's official packages.  Every Ubuntu package name appears exactly
once — there is no overlap.

---

#### 🔴 Hard Replace — dpkg `Conflicts` + `Replaces` + `Provides`

User **cannot** install both.  Dpkg removes the Ubuntu package at install time.

| # | AnduinOS Package | Ubuntu Package Removed | Provides? | Notes |
|---|---|---|---|---|
| 1 | `anduinos-no-snapd` | `snapd` | — | APT pin (-10); postinst unmounts & purges `/snap`, `/var/snap` |
| 2 | `anduinos-desktop` | `ubuntu-desktop` | `yaru-theme-gnome-shell` | Metapackage — also kills the 7 packages below |
| 3 | 〃 | `yaru-theme-gnome-shell` | 〃 | 〃 |
| 4 | 〃 | `update-notifier` | 〃 | 〃 |
| 5 | 〃 | `update-notifier-common` | 〃 | 〃 |
| 6 | 〃 | `update-manager` | 〃 | 〃 |
| 7 | 〃 | `update-manager-core` | 〃 | 〃 |
| 8 | 〃 | `ubuntu-release-upgrader-core` | 〃 | 〃 |
| 9 | 〃 | `ubuntu-release-upgrader-gtk` | 〃 | 〃 |
| 9a | 〃 | `whoopsie` | 〃 | Error reporting → Ubuntu servers |
| 10 | `anduinos-session` | `ubuntu-session` | yes | + postinst purges `10_ubuntu-session.gschema.override` |
| 11 | `anduinos-gnome-extensions` | `gnome-shell-ubuntu-extensions` | yes | Metapackage — AnduinOS-curated extension set |
| 13 | `anduinos-software-properties-common` | `software-properties-common` | yes | Patches `add-apt-repository` → `--distro=ubuntu` |
| 15 | `firefox-anduinos` | `firefox` | — | Mozilla Apt `.deb`, not the snap wrapper |
| 16 | `firmware-sof-anduinos` | `firmware-sof-signed` | yes | Legacy suites only (`noble`/`resolute`/`stonking`); monthly stable refresh from `thesofproject/sof-bin` while 26.04 LTS stays frozen on `2025.12`. **Retired for Ubuntu 27.04+** (use official `firmware-sof-signed`) |
| 17 | `alsa-ucm-conf-anduinos` | `alsa-ucm-conf` | yes | Legacy suites only (`noble`/`resolute`/`stonking`), pinned at `2026-11-16` (`Syntax <= 8` cap). **Retired for Ubuntu 27.04+** (use official `alsa-ucm-conf`) |
| 18 | `plymouth-anduinos` | `plymouth-theme-spinner` | yes | Boot splash in `themes/anduinos/` namespace |
| 19 | `gnome-shell-extension-appindicator-anduinos` | `gnome-shell-extension-appindicator` | yes | Same UUID: `appindicatorsupport@rgcjonas.gmail.com` |
| 20 | `gnome-shell-extension-dash-to-panel-anduinos` | `gnome-shell-extension-dash-to-panel` | yes | Same UUID: `dash-to-panel@jderose9.github.com` |
| 21 | `gnome-shell-extension-desktop-icons-ng-anduinos` / `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` | `gnome-shell-extension-desktop-icons-ng` | yes | Same UUID: `ding@rastersoft.com`; GTK 3 variant frozen to legacy suites (`noble`/`resolute`/`stonking`) and **retired for Ubuntu 27.04+** (GTK 4 only; see §D.3) |

---

#### 🟡 Dual Recommend — `anduinos-X | ubuntu-X`

Defined in `anduinos-desktop-core` as alternative `Depends`.  The AnduinOS
version is listed first (preferred), but the user can `apt install ubuntu-X`
to switch back.

| Preferred (AnduinOS) | Fallback options | Line | Notes |
|---|---|---|---|
| `anduinos-session` | `ubuntu-session` \| `gnome-session` | 52 | |
| `firmware-sof-anduinos` | `firmware-sof-signed` | 107–109 | Legacy suites (`noble`/`resolute`/`stonking`) only; Ubuntu 27.04+ depends on & recommends official `firmware-sof-signed` directly |
| `alsa-ucm-conf-anduinos` | `alsa-ucm-conf` | 110–112 | Legacy suites (`noble`/`resolute`/`stonking`) only; Ubuntu 27.04+ depends on & recommends official `alsa-ucm-conf` directly |
| `anduinos-wallpapers` | `ubuntu-wallpapers` | — | `Provides` only — `gnome-shell` hard-depends on `ubuntu-wallpapers`, satisfied without pulling the real package |

---

#### 🟢 Soft Override — files only, package stays

These replace Ubuntu **files** without removing the Ubuntu **package**.

| AnduinOS Package | Files overridden | Mechanism |
|---|---|---|
| `base-files` | `os-release`, `lsb-release`, `issue`, `issue.net`, `ubuntu-logo-*.png`, `legal` | Epoch `1:` outranks Ubuntu |
| `anduinos-apt-config` | APT sources (`packages.anduinos.com`) + preferences | Dual pin: `origin` (domain) + `release o=` (Origin field), both at priority 1001; also shipped as `anduinos-apt-config-dev` (→ `apkg-dev.aiursoft.com`) and `anduinos-apt-config-for-china` (→ `packages.aiursoft.cn`, same production channel) |
| `anduinos-mimeapps` | `gnome-mimeapps.list` | `dpkg-divert` (original → `.ubuntu-original`) |
| `anduinos-input-method-policy` | Mozc login initialization script | `dpkg-divert`; input sources stay under installer and user control |

`anduinos-rime` is intentionally absent from this override table. Starting
with `2.0.1-2`, it owns only Rime Ice resources and an additive distribution
patch; it is not part of the default desktop package set. Starting with
`2.0.1-3`, Rime loads that patch from the shared
`/usr/share/rime-data/default.custom.yaml`, so package updates propagate without
copying configuration into `/etc/skel` or user homes. Ubuntu's `default.yaml`
and `language-selector-common` files remain untouched. The `2.0.1-2`
post-install script only removes diversions left by older releases and can
disappear after the migration release.

---

#### Cascading removal

`anduinos-desktop` → `anduinos-desktop-core` → `anduinos-no-snapd` triggers:

```
anduinos-desktop  ──Conflicts──→  ubuntu-desktop
                              →  yaru-theme-gnome-shell
                              →  update-notifier, update-notifier-common
                              →  update-manager, update-manager-core
                              →  ubuntu-release-upgrader-core, ubuntu-release-upgrader-gtk
                              →  whoopsie
      │
      ├─Depends──→ anduinos-desktop-core
      │            └─Depends──→ anduinos-session | ubuntu-session | gnome-session
      │                       → firmware-sof-anduinos | firmware-sof-signed
      │                       → alsa-ucm-conf-anduinos | alsa-ucm-conf
      │                       → anduinos-rime
      │
      ├─Depends──→ anduinos-no-snapd  ──Conflicts──→ snapd
      │
      └─Recommends─→ anduinos-software-properties-common
                   → anduinos-desktop-apps
                     ├─Recommends─→ anduinos-driver-center ─┐
                     └─Recommends─→ anduinos-oobe ──────────┴─Depends─→ anduinos-secureboot-toolkit
```

**Total: 23 Ubuntu packages removed or pinned out.**

---

#### 🟦 Brand Packages — AnduinOS only, no Ubuntu conflict

These ship files or declare dependencies without replacing any Ubuntu package.

| Package | Type | Description |
|---|---|---|
| `anduinos-container` | Metapackage | Minimal container base (shell, networking, sudo, editor) |
| `anduinos-boot-tools` | Boot tools | Existing initrd verifier, Dracut proof module, and migration safety hooks |
| `anduinos-core-system` | Metapackage | Core system foundation (kernel, networking, boot, firmware, APT, security) |
| `anduinos-kernel-parameters` | Config | AnduinOS 2.0 desktop GRUB drop-in enabling `preempt=full` on Ubuntu's generic kernel |
| `anduinos-desktop-apps` | Metapackage | Default application selection (browser, office, media, utilities) |
| `anduinos-archive-keyring` | Core | GPG keys for AnduinOS APT repositories |
| `anduinos-fonts` | Fonts | Cascadia Code, Nerd Fonts Symbols, Noto Sans/Serif, Twemoji |
| `anduinos-theme` | Metapackage | AnduinOS theme stack (Fluent GTK + Fluent icons + fonts + wallpapers) |
| `anduinos-fluent-gtk-theme` | Theme | Fluent UI GTK theme |
| `anduinos-fluent-icon-theme` | Theme | Fluent UI Icon theme |
| `anduinos-gdm3-wallpaper` | Theme | GDM3 dynamic wallpaper engine |
| `anduinos-appearance` | App | Taskbar layout switcher (Centered / Classic) |
| `anduinos-appstore` | App | Flatpak-based app store with Flathub remote |
| `anduinos-control-panel` | App | GTK4/libadwaita category hub for system settings, hardware tools, accounts, applications, appearance, and recovery |
| `anduinos-whisper-framework` | Optional service | Local PipeWire and whisper.cpp speech-recognition framework with the multilingual Base model |
| `anduinos-whisper-gtk` | Optional app | Voice Typing settings, microphone training, global shortcut, and non-focusing GNOME overlay |
| `anduinos-driver-center` | App | Focused GTK4 driver manager for graphics, Xbox controllers, and Secure Boot trust |
| `anduinos-btrfs-snapshots-manager` | App | GTK4/libadwaita manager for symmetric System and Personal Files Btrfs snapshots, automatic retention, file recovery, and guarded system rollback |
| `anduinos-rescue-center` | Live app | GTK4/libadwaita rescue environment for discovering offline AnduinOS installations and recovering systems, accounts, files, and Btrfs snapshots |
| `anduinos-dracut-migration` | Migration | Retry-safe bootstrap that moves existing installations from initramfs-tools to the published pure-Dracut package set |
| `anduinos-live-layers` | Core | Dracut Live root integration, temporary/persistent overlay composition, expanded-USB GPT repair, `/cdrom`, and installer source contracts |
| `anduinos-secureboot-toolkit` | Library | Shared Secure Boot, MOK enrollment, and DKMS signing health/repair backend and UI |
| `anduinos-deskmon` | Service | Desktop monitoring / hardware info agent |
| `anduinos-system-tweaks` | Config | System tuning (swappiness, I/O scheduler, sysctl) |
| `anduinos-system-tweaks-server` | Service | Background service for system tweaks |
| `anduinos-templates` | Data | Default file templates (`~/Templates`) |
| `anduinos-dconf-runtime` | Core | dconf profile and dpkg trigger runtime for GNOME system defaults |
| `anduinos-dconf-defaults` | Config | dconf / gsettings defaults for GNOME |
| `anduinos-gnome-shell-locale` | Locale | GNOME Shell locale / text overrides |
| `anduinos-live-settings` | Config | Dracut Live-session regional setup and Live-only systemd policy; removed before target bootloader setup |

#### Kernel ownership contract

The canonical owner of kernel availability is `anduinos-core-system`. It
depends on Ubuntu's `linux-generic-hwe-26.04` on Resolute and `linux-generic`
on Stonking. Both metapackages retain the matching image and headers. The
installed Resolute desktop reaches its kernel through this mandatory chain:

```
anduinos-desktop
  -> anduinos-desktop-core
    -> anduinos-core-system
      -> linux-generic-hwe-26.04
        -> linux-image-generic-hwe-26.04
        -> linux-headers-generic-hwe-26.04
```

This dependency chain, rather than an ISO build script, must install and retain
the kernel. ISO builders must not directly install the split image or headers
metapackages or add a different kernel track alongside the suite's selection. The
native installer copies the packaged Live filesystem, retains the kernel
packages in the target, regenerates the target Dracut initrd and bootloader
configuration, and verifies that at least one kernel has a matching initrd.

AnduinOS has fully adopted Dracut as its only supported initramfs generator;
support for `initramfs-tools` has been discontinued. Legacy migration and
compatibility helpers exist only to transition systems to Dracut, not to
maintain a second supported boot stack. New packages and boot integrations
must target Dracut rather than introduce `initramfs-tools` dependencies or hooks.

AnduinOS owns one early-boot stack: `anduinos-core-system` depends directly on
`dracut`, `dracut-core`, and `dracut-install`, and conflicts with Casper and the
complete initramfs-tools/finalrd stack. Existing Resolute systems receive
`anduinos-dracut-migration` through the independently upgradable desktop
metapackage, keeping host boot migration out of shared APT and container
layers. Its timer waits until every required pure-Dracut candidate is
published, rejects any APT plan that removes an `anduinos-*` package, replaces
the generator stack in one transaction, and validates every generated image
with `lsinitrd` before recording completion. The PackageKit bootstrap,
synchronous boot-tools guard, power-loss, atomic-GRUB, and fallback implementation
and its release qualification contract are documented in
[`anduinos-dracut-migration/DESIGN.md`](anduinos-dracut-migration/DESIGN.md).

`anduinos-core-system` is a dependency-only metapackage. `anduinos-boot-tools`
owns the existing boot scripts and Dracut proof module formerly shipped by core;
Plymouth and Disk Snapshots Manager depend on it directly. This split preserves
the verifier path, migration state, and module names. During upgrade it removes
the old core diversions and restores the Ubuntu-provided `update-initramfs` and
`update-grub` entry points. It installs no replacement for either command.
Kernel updates and trigger ordering remain the responsibility of Ubuntu packages.

`anduinos-kernel-parameters` has a separate responsibility: it owns the desktop
boot policy, not the kernel binary. It installs
`/etc/default/grub.d/99-anduinos-desktop.cfg`, appends `preempt=full`, conflicts
with `lowlatency-kernel`, refreshes GRUB on a real installed system, and marks a
reboot as required. Its maintainer scripts defer GRUB work inside a chroot. The
package also depends on the same suite-specific metapackage so that installing
the policy standalone cannot leave it paired with an unsupported kernel track.

`anduinos-desktop` recommends `anduinos-kernel-parameters` on Resolute. The
official ISO is built with recommends enabled, so both
`anduinos-core-system` and `anduinos-kernel-parameters` remain installed in the
final desktop system. Keeping the policy as a recommendation is intentional:
server and container variants inherit the core HWE kernel contract without
inheriting the desktop latency policy. Removing the parameter package removes
`preempt=full`; it must not make the system's HWE kernel autoremovable because
`anduinos-core-system` still owns that hard dependency.

Systems upgraded from older images may still have `linux-generic` as an
automatically installed, now-unused metapackage because older AnduinOS packages
depended on it while the ISO separately installed the split HWE image and
headers metapackages. The expected migration is to install
`linux-generic-hwe-26.04`, leave the running kernel intact, and allow APT to
offer only the obsolete Generic metapackage for later autoremove. Package
maintainer scripts must not purge kernels or rewrite the user's APT manual/auto
marks to force convergence.

Future changes must preserve these invariants:

- `anduinos-core-system` keeps a hard dependency on the suite's supported kernel
  metapackage; adding a suite must not leave the system without a kernel.
- `anduinos-kernel-parameters` remains a separable desktop policy package.
- ISO construction obtains the kernel through the AnduinOS package graph.
- Installed-system cleanup never treats kernel packages as Live-only payloads.
- Migration between kernel tracks is expressed through dependencies and is
  validated with APT upgrade and autoremove simulations; it is never
  implemented by maintainer-script package purges.

AnduinBook OEM kernel work is outside this contract and remains a separate
future hardware-enablement track.

### Monthly Update Manual

All external sources must be checked **at least once per month** to keep packages from falling behind upstream. This section is the step-by-step checklist.

Fluent may follow the latest pinned upstream commit; Apkg follows published NuGet versions, and SOF follows stable releases.
ALSA UCM and xpadneo temporarily use pinned development snapshots. Switch each to the first suitable stable release without losing the currently shipped functionality; after that, update only to stable releases.
Never roll upstream source back to an older release or lower `PackageVersion` relative to `master`; bump affected package revisions when their contents change.

---

#### A. Quick Checklist (5 min triage)

Run through this table each month. If anything has changed upstream, follow the detailed steps in the matching section below.

| # | What | Where to check | Update action |
|---|---|---|---|
| 1 | **Apkg client** | `apkg/download.sh` (`VERSION`) + [apkg-nuget] | Update version and checksums → section B.4 |
| 2 | **Fluent GTK theme** | `anduinos-fluent-gtk-theme/download.sh` **and** `anduinos-gdm3-wallpaper/download.sh` (commit) + [gtk-repo] | Update both commits & revisions together → section B |
| 3 | **Fluent icon theme** | `anduinos-fluent-icon-theme/download.sh` (commit) + [icon-repo] | Update commit → section B |
| 4 | **ALSA UCM Conf** | `alsa-ucm-conf-anduinos/download.sh` (commit + `MAX_UCM_SYNTAX`) + [alsa-repo] | Update commit only within `libasound2t64` syntax ceiling → section B |
| 5 | **SOF firmware** | `firmware-sof-anduinos/download.sh` (`SOF_VERSION`) + [sof-releases] | Update version → section C |
| 6 | **Xbox Controller Driver** | `anduinos-xbox-controller-driver/download.sh` (`COMMIT_ID`, `VERSION`) + [xpadneo-repo] | Update commit + DKMS version in scripts → section B |
| 7 | **Pinned native upstream builds** | `anduinos-uresourced/build.sh` ([uresourced-tags]) + `anduinos-recovery-env/build.py` (`LVGL_VERSION`, [lvgl-releases]) | Check stable tags; update when relevant fixes ship → section B.5 |
| 8 | **GNOME Shell version map** | `lib/gnome-versions.sh` — compare with Ubuntu's `gnome-shell` package for each supported suite | Update map & audit extensions for pruning → section D |
| 9 | **GNOME Shell extensions (10 auto + 2 DING)** | 10 packages via `lib/resolve-gnome-ext.py`; **2 DING packages** (`gnome-shell-extension-desktop-icons-ng*-anduinos/download.sh`) use hardcoded EGO review zip IDs | Check EGO `pk` IDs for `ding@rastersoft.com`; bump revisions when publishing updates → section D |
| 10 | **Upstream-derived `.deb` & `prod` freshness** | `firefox-anduinos` (Mozilla APT) + 4 Ubuntu-derived `.aosproj` packages (`base-files`, `plymouth-anduinos`, `anduinos-software-properties-common`, `firmware-sof-anduinos`) | Verify mirrors **and** check that `packages.anduinos.com` (`prod`) is not lagging behind `apkg-dev` / Mozilla → section E |

**Explicitly excluded from the monthly routine (on-demand only):** `anduinos-bash-guess-command` (`carapace-bin` is an offline corpus generator, not packaged into the `.deb`), `anduinos-why-ai` (pinned GGUF weight), and `anduinos-whisper-worker` (pinned Whisper weight). Keep their versions and hashes pinned; upgrade only when intentionally refreshing the corpus or model.

[sof-releases]: https://github.com/thesofproject/sof-bin/releases
[alsa-repo]: https://github.com/alsa-project/alsa-ucm-conf
[gtk-repo]: https://github.com/vinceliuice/Fluent-gtk-theme/
[icon-repo]: https://github.com/vinceliuice/Fluent-icon-theme/
[xpadneo-repo]: https://github.com/atar-axis/xpadneo/
[apkg-nuget]: https://www.nuget.org/packages/Aiursoft.Apkg.Client
[uresourced-tags]: https://gitlab.freedesktop.org/benzea/uresourced/-/tags
[lvgl-releases]: https://github.com/lvgl/lvgl/releases

---

#### B. Pinned Upstream Packages

Five `download.sh` scripts across four upstream git repos (`anduinos-fluent-gtk-theme`, `anduinos-gdm3-wallpaper`, `anduinos-fluent-icon-theme`, `alsa-ucm-conf-anduinos`, and `anduinos-xbox-controller-driver`) pin to a specific commit hash. Both the **commit hash** and the **`.aosproj` PackageVersion** must be updated together. The Apkg client (NuGet) and low-frequency native source builds (`uresourced`, `lvgl`) are covered in sections B.4 and B.5.

##### B.1 Check for updates

```bash
# Fluent GTK theme (upstream on GitHub)
git ls-remote https://github.com/vinceliuice/Fluent-gtk-theme.git HEAD

# Fluent icon theme (upstream on GitHub)
git ls-remote https://github.com/vinceliuice/Fluent-icon-theme.git HEAD

# ALSA UCM Conf (upstream: alsa-project/alsa-ucm-conf)
git ls-remote https://github.com/alsa-project/alsa-ucm-conf.git HEAD

# Xbox Controller Driver (upstream on GitHub)
git ls-remote https://github.com/atar-axis/xpadneo.git HEAD
```

Compare upstream HEAD with the pinned commit in each `download.sh`, then select a reference according to the policy above. A different HEAD does not automatically authorize a development snapshot after a package has switched to stable releases.

For **ALSA UCM Conf**, check the upstream `configure.ac` for the version. For **Fluent** packages, check [GitHub releases](https://github.com/vinceliuice/Fluent-gtk-theme/releases) for the current upstream version (informational — not encoded in PackageVersion).

> **⚠️ ALSA UCM2 Syntax compatibility trap & 27.04+ retirement:** `alsa-ucm-conf-anduinos` is **frozen to legacy suites (`noble-addon`, `resolute-addon`, `stonking-addon`) and retired for Ubuntu 27.04+**—do **not** add 27.04 or newer suites to its `TargetSuites` (`anduinos-desktop-core` scopes the legacy entries strictly to `noble`/`resolute`/`stonking`, and its contract test enforces declaring official `alsa-ucm-conf` for any new suite). For legacy suites, do **not** blindly advance `alsa-ucm-conf-anduinos` to upstream `HEAD`: upstream UCM2 profiles can adopt a newer `Syntax N` level (for example, commit `4bbf5cc` bumped `HDA.conf` and `sof-hda-dsp.conf` to `Syntax 10` for an unreleased `alsa-lib`) before Ubuntu's `libasound2t64` supports it (Resolute `1.2.15.3` and Stonking `1.2.16.1` support up to `Syntax 8`), which causes `alsaucm` to fail with `Incompatible syntax` (`-22`) and breaks Intel SOF/HDA audio routing on real hardware. Keep `MAX_UCM_SYNTAX` in `alsa-ucm-conf-anduinos/download.sh` aligned with target suites' `libasound2t64`, keep `scripts/verify-ucm-syntax.py` enforced, and verify `sudo alsaucm listcards` on a real machine after upgrading.

##### B.2 Apply the update

For each outdated package, update **two files**:

1. **`download.sh`** — update the commit variable to the selected full commit hash
2. **`*.aosproj`** — bump the Debian revision suffix in `<PackageVersion>` (e.g. `-1` → `-2`)

Example diff for Fluent GTK theme:

```diff
# download.sh
-FLUENT_GTK_COMMIT="9fc5291"
+FLUENT_GTK_COMMIT="a1b2c3d"

# anduinos-fluent-gtk-theme.aosproj
-<PackageVersion>2.0.0~rc2-1+$(SuiteShortName)</PackageVersion>
+<PackageVersion>2.0.0~rc2-2+$(SuiteShortName)</PackageVersion>
```

For xpadneo, also update `VERSION` to the result of `git describe --tags <pinned-commit>`; it determines the DKMS source directory and configuration. Keep the same `VERSION` in `scripts/postinst.sh` and `scripts/prerm.sh`. Fluent GTK is used by both `anduinos-fluent-gtk-theme` and `anduinos-gdm3-wallpaper`: update and bump both packages together.

##### B.3 Rebuild and verify

```bash
cd <package-dir>
apkg publish
```

##### B.4 Apkg client

The `apkg` package extracts the framework-dependent client from an official NuGet package. Once per month, compare `VERSION` in `apkg/download.sh` with the latest stable [Aiursoft.Apkg.Client release][apkg-nuget]. When a new release is available:

1. Update `VERSION` in `apkg/download.sh`; `PACKAGE` and `PACKAGE_URL` are derived from it.
2. Download the official `.nupkg` and update `PACKAGE_SHA256` with `sha256sum`.
3. Set `SOURCE_COMMIT` to the commit matching that release, download its `LICENSE`, and update `LICENSE_SHA256`.
4. Update `<PackageVersion>` in `apkg/apkg.aosproj` to the upstream version with Debian revision `-1`; if only the packaging changes, increment that revision instead.
5. Recreate and verify the payload:

   ```bash
   cd apkg
   bash download.sh
   apkg lint --path .
   apkg build --path .
   ```

Practical one-time checklist for this package:

```bash
# 1) Find latest stable version from NuGet
curl -sSL https://api.nuget.org/v3-flatcontainer/aiursoft.apkg.client/index.json \
  | sed -n 's/.*\"versions\":\[\(.*\)\].*/\\1/p' \
  | tr -d '[]\" ' \
  | tr ',' '\n' \
  | tail -n 1

# 2) Verify payload and metadata from that version
VERSION=<new-version>
curl -L -o /tmp/aiursoft.apkg.client.${VERSION}.nupkg \
  https://www.nuget.org/api/v2/package/Aiursoft.Apkg.Client/${VERSION}
sha256sum /tmp/aiursoft.apkg.client.${VERSION}.nupkg
SOURCE_COMMIT=$(unzip -p /tmp/aiursoft.apkg.client.${VERSION}.nupkg '*.nuspec' \
  | grep -m1 "commit=" | sed -n 's/.*commit="\\([^\"]*\\)".*/\\1/p')
curl -L https://raw.githubusercontent.com/aiursoftweb/apkg/${SOURCE_COMMIT}/LICENSE -o /tmp/apkg.license
sha256sum /tmp/apkg.license

# 3) Local build + install smoke check
cd apkg
bash download.sh
apkg lint --path .
apkg build --path .
sudo apt install -y --allow-downgrades ./bin/apkg_*_amd64.deb
```

Do not commit `apkg/deploy/`; it is regenerated by `download.sh` during the build.

##### B.5 Low-frequency pinned native builds (`uresourced`, `lvgl`)

Two native packages fetch a pinned upstream source tag during build:

- `anduinos-uresourced/build.sh` — pins a `benzea/uresourced` release tag (`uresourced-vX.Y.Z.tar.bz2`).
- `anduinos-recovery-env/build.py` — pins `LVGL_VERSION` from `lvgl/lvgl`.

Check their upstream stable tags monthly. Upgrade only when a new stable tag carries relevant bug, security, or compatibility fixes, bump `<PackageVersion>` in the corresponding `.aosproj`, and run that package's release tests.

---

#### C. Firmware SOF (Version-Pinned Tarball)

`firmware-sof-anduinos` replaces Ubuntu's SOF firmware with a newer Intel `sof-bin` release tarball on legacy suites (`noble-addon`, `resolute-addon`, `stonking-addon`).

> **⚠️ Retired for Ubuntu 27.04+:** Do **not** add Ubuntu 27.04 or any later suite to `firmware-sof-anduinos`'s `TargetSuites` or `UpstreamSuiteMapping`. `anduinos-desktop-core` scopes the legacy entries strictly to `noble`/`resolute`/`stonking`, and its contract test enforces declaring Ubuntu's official `firmware-sof-signed` directly for any suite after `stonking-addon`. Keep monthly updates strictly for existing legacy suites (especially 2.0 LTS / Resolute, where Ubuntu stays frozen on `2025.12`).

> **⚠️ Version sync trap:** When upgrading `SOF_VERSION` in `download.sh`, also increment the Debian revision in `.aosproj` (`PackageVersion`) so CI publishes a new package. Keep the existing AnduinOS version and suite suffix conventions.

##### C.1 Check for updates

Visit [sof-bin releases](https://github.com/thesofproject/sof-bin/releases) and compare the latest tag against `SOF_VERSION` in `firmware-sof-anduinos/download.sh`.

##### C.2 Apply the update

Update **both files**:

```diff
# download.sh
-SOF_VERSION="2025.12.2"
+SOF_VERSION="2026.09.2"   # update to new release tag

# firmware-sof-anduinos.aosproj
-<PackageVersion>2.0.2-1+$(SuiteShortName)</PackageVersion>
+<PackageVersion>2.0.2-2+$(SuiteShortName)</PackageVersion>   # bump packaging revision
```

The downloaded Intel tarball and extracted cache under `deploy/` are **not** committed — the CI regenerates them at build time via `download.sh`.

##### C.3 Rebuild and verify

```bash
cd firmware-sof-anduinos
apkg publish
```

---

#### D. GNOME Shell Extensions (16 packages: 10 auto-resolved, 2 pinned-ID DING, 4 first-party)

Of the 16 `gnome-shell-extension-*` packages in this repository:

- **10 packages** are resolved dynamically at build time via `lib/resolve-gnome-ext.py` against `extensions.gnome.org`.
- **2 DING packages** (`gnome-shell-extension-desktop-icons-ng-anduinos` and `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos`) currently pin explicit `extensions.gnome.org` review download zip IDs in `download.sh` and must be checked explicitly.
- **4 first-party extensions** (`anduinos-loc`, `no-power-icon`, `noti-bottom-right`, `proxy-switcher`) are maintained directly in `assets/`.
- *(Retired in 2.1.1-1)*: The three third-party `accent-*-theme@brgvos` extensions were folded into the native C user service [`anduinos-theme-sync`](anduinos-theme-sync/src/theme-sync.c) and replaced with empty `oldlibs` transitional dummy packages (not recommended on fresh installs; cleanly auto-removable after `apt upgrade`, and to be dropped completely on Ubuntu 27.04+).

Three things need regular attention:

##### D.1 GNOME Shell version map (`lib/gnome-versions.sh`)

This file maps Ubuntu suite codenames to GNOME Shell major versions. It must be updated whenever:

- A new Ubuntu release ships (new suite codename + new GNOME Shell version)
- An existing Ubuntu point-release updates its GNOME Shell version (rare)

To check:

```bash
# For each supported suite, check what GNOME Shell version Ubuntu ships:
apt-cache policy gnome-shell  # (run on each supported Ubuntu release)
```

If a mismatch is found, update `lib/gnome-versions.sh`:

```bash
declare -A GNOME_TARGETS=(
    [noble]=46      # Ubuntu 24.04 LTS
    [resolute]=50   # Ubuntu 26.04 LTS
    [stonking]=51   # Ubuntu 26.10
    # ^ update or add entries as needed
)
```

After bumping the affected package versions, CI will build them with the updated GNOME version map; the resolver selects the appropriate upstream extension during each build. On every GNOME Shell major bump, also run a **pruning audit** (see [DEV_GUIDE.md](DEV_GUIDE.md#engineering-controllability-and-scope-discipline)): retire any extension whose capability is absorbed upstream and evaluate consolidating trivial single-purpose patches.

##### D.2 Extension `.aosproj` version numbers

Each extension has its own `<PackageVersion>` in its `.aosproj`. Bump the Debian revision suffix (e.g. `-1` → `-2`) when packaging changes or when a new upstream build must be published. The resolver fetches the latest compatible extension code during that build; CI skips package versions that are already published.

```diff
-<PackageVersion>2.0.3-1+$(SuiteShortName)</PackageVersion>
+<PackageVersion>2.0.3-2+$(SuiteShortName)</PackageVersion>
```

##### D.3 Special-cased extensions: desktop-icons-ng (`ding@rastersoft.com`)

AnduinOS dual-maintains two Desktop Icons NG packages on legacy suites (`noble`, `resolute`, `stonking`) — [`gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos`](gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos/README.md) (v85, GTK 3) and [`gnome-shell-extension-desktop-icons-ng-anduinos`](gnome-shell-extension-desktop-icons-ng-anduinos/README.md) (v105 GTK 4 on Resolute/Stonking; v85 GTK 3 on Noble). Both packages conflict with Ubuntu's `gnome-shell-extension-desktop-icons-ng` (same UUID `ding@rastersoft.com`) and with each other:

- **Suite defaults:** Noble (GNOME 46) and Resolute (AnduinOS 2.0.x, GNOME 50) default to the GTK 3 package for fresh installs because GTK 4 suffered regressions on Resolute. Stonking (AnduinOS 2.1.x, GNOME 51) defaults to the GTK 4 package as the forward path.
- **Upgrade preservation (legacy suites):** On `noble-addon`, `resolute-addon`, and `stonking-addon`, `anduinos-gnome-extensions` declares the two packages as `|` `Recommends` alternatives (GTK 3 first on Noble/Resolute; GTK 4 first on Stonking), so ordinary `apt upgrade` preserves whichever variant a user already has installed rather than forcing a swap (for example, existing Resolute 2.0.0–2.0.3 systems that shipped GTK 4 stay on GTK 4 unless the user switches explicitly).
- **Retirement for Ubuntu 27.04+ (post-Stonking):** `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` is **frozen to `noble`, `resolute`, and `stonking` only**. Do **not** add Ubuntu 27.04 or any later suite to its `TargetSuites`; newer suites ship the GTK 4 package (`gnome-shell-extension-desktop-icons-ng-anduinos`) exclusively via `anduinos-gnome-extensions` (enforced by contract tests in both packages). Existing 2.0 / 2.1 installations on supported legacy suites remain unaffected and continue to receive fixes without forced migration.
- **Monthly check:** Because both `download.sh` scripts pin explicit `extensions.gnome.org/review/download/<pk>.shell-extension.zip` URLs instead of calling `lib/resolve-gnome-ext.py`, check `https://extensions.gnome.org/extension-info/?uuid=ding@rastersoft.com` monthly to confirm the pinned `pk` IDs match the latest compatible release for each supported GNOME Shell version.

---

#### E. Upstream-Derived Packages

Five packages derive from upstream `.deb` packages at build time via `UpstreamUrl`:

| Package | Upstream source | Repository |
|---|---|---|
| `base-files` | `base-files` | Ubuntu mirror |
| `firmware-sof-anduinos` | `firmware-sof-signed` | Ubuntu mirror |
| `plymouth-anduinos` | `plymouth-theme-spinner` | Ubuntu mirror |
| `anduinos-software-properties-common` | `software-properties-common` | Ubuntu mirror |
| `firefox-anduinos` | `firefox` | Mozilla APT (`packages.mozilla.org`) |

These are rebuilt by CI and pull the latest upstream source at build time, so the **upstream base** stays up-to-date. `firmware-sof-anduinos` still needs the separate Intel release check from section C.

**Monthly check**: confirm the mirrors (`https://mirror.aiursoft.com/ubuntu` and `https://packages.mozilla.org/apt`) are syncing correctly, **and** compare published versions on `packages.anduinos.com` (`prod`) against `apkg-dev.aiursoft.com` (`master`) and Mozilla APT. Because `firefox-anduinos` encodes `$(UpstreamVersion)` dynamically, `master` picks up new Mozilla releases whenever CI runs, whereas `prod` only advances when the `prod` branch is promoted/rebuilt — do not let production Firefox fall behind Mozilla security releases.

---

#### F. Internal Infrastructure (As-Needed)

These URLs are not on a monthly schedule, but should be reviewed whenever infrastructure changes:

| Reference | File | Purpose |
|---|---|---|
| `https://apkg-dev.aiursoft.com` | `.gitlab-ci.yml` (dev CI target) | APKG build server (dev) |
| `https://apkg.aiursoft.com` | `.gitlab-ci.yml` (prod CI target) | APKG build server (production) |
| `https://apkg-dev.aiursoft.com/artifacts/certs/anduinos` | `anduinos-archive-keyring.aosproj:17` | GPG signing key |
| `https://apkg-dev.aiursoft.com/artifacts/anduinos/` | `anduinos-apt-config-dev/deploy/**/*.sources` | APT repo (dev channel) |
| `https://packages.anduinos.com/artifacts/anduinos/` | `anduinos-apt-config/deploy/**/*.sources` | APT repo (production channel) |
| `https://packages.aiursoft.cn/artifacts/anduinos/` | `anduinos-apt-config-for-china/assets/**/*.sources` | APT repo (production mirror for China) |
| `https://nupkg.aiursoft.com/v3/index.json` | `nuget.config:5` | NuGet source for build tools |
| `https://dl.flathub.org/repo/flathub.flatpakrepo` | `anduinos-appstore/scripts/postinst.sh:4` | Flathub remote |
| `https://mirror.aiursoft.com/ubuntu` | Multiple `.aosproj` files | Ubuntu mirror |

---

#### G. Monthly Update Order

When doing a full monthly triage, follow this order — earlier packages are dependencies of later ones:

1. **Apkg client** (build tool; update and verify it first)
2. **Fluent icon theme** + **Fluent GTK theme** (no deps)
3. **ALSA UCM Conf** + **SOF firmware** (alsa-ucm-conf depends on nothing; SOF recommends alsa-ucm-conf but doesn't build-depend on it)
4. **GNOME Shell extension** version audits (no cross-deps)
5. **GNOME version map** update (triggers extension rebuilds)
6. **Ubuntu-derived packages** (no cross-deps; build picks up latest)
7. **Meta-packages** — rebuild last (`anduinos-desktop`, `anduinos-desktop-core`, `anduinos-gnome-extensions`, `anduinos-theme`)

For each updated package, push to `master` — CI runs `apkg publish && apkg push` automatically.

#### H. One-command conversion script

One-command conversion from a standard Ubuntu installation to AnduinOS.

```bash
sudo -v

# Variables for APT repository and GPG key
APKG_SERVER="https://packages.anduinos.com"
CERT_NAME="anduinos"
KEYRING_PATH="/usr/share/keyrings/anduinos-archive-keyring.gpg"
SUITE="$(lsb_release -sc)-addon"

# Make sure is Ubuntu 26.04 Resolute:
if [[ "$(lsb_release -rs)" != "26.04" ]]; then
    echo "This script is designed for Ubuntu 26.04 Resolute. Exiting."
    exit 1
fi

# Update package lists and install prerequisites for adding the AnduinOS repository
sudo apt update
sudo apt install -y curl gnupg2 ca-certificates

# Create the keyring directory and download the AnduinOS GPG key
sudo mkdir -p /usr/share/keyrings
curl -sL "${APKG_SERVER}/artifacts/certs/${CERT_NAME}" \
    | sed '1s/^\xEF\xBB\xBF//' \
    | gpg --dearmor \
    | sudo tee "${KEYRING_PATH}" > /dev/null

# Add the AnduinOS repository to the sources list
sudo tee /etc/apt/sources.list.d/anduinos.sources > /dev/null <<EOF
Types: deb
URIs: ${APKG_SERVER}/artifacts/anduinos/
Suites: ${SUITE}
Components: main
Architectures: amd64
Signed-By: ${KEYRING_PATH}
EOF

# Update the package lists and install AnduinOS packages while removing conflicting Ubuntu packages
sudo apt update
sudo apt install -y \
    anduinos-desktop \
    anduinos-desktop-apps \
    anduinos-gnome-extensions \
    anduinos-appstore \
    anduinos-theme \
    anduinos-wallpapers \
    anduinos-fonts \
    anduinos-no-snapd \
    anduinos-session \
    anduinos-software-properties-common \
    anduinos-driver-center \
    anduinos-system-tweaks \
    firefox-anduinos \
    gnome-shell-extension-appindicator-anduinos \
    gnome-shell-extension-dash-to-panel-anduinos \
    gnome-shell-extension-desktop-icons-ng-anduinos \
    plymouth-anduinos \
    alsa-ucm-conf-anduinos \
    firmware-sof-anduinos \
    dracut \
    snapd- \
    firefox- \
    ubuntu-session- \
    ubuntu-desktop- \
    ubiquity-slideshow-ubuntu- \
    yaru-theme-gnome-shell- \
    gnome-shell-ubuntu-extensions- \
    update-notifier- \
    update-notifier-common- \
    update-manager- \
    update-manager-core- \
    ubuntu-release-upgrader-core- \
    ubuntu-release-upgrader-gtk- \
    whoopsie- \
    software-properties-gtk- \
    software-properties-common- \
    firmware-sof-signed- \
    alsa-ucm-conf- \
    plymouth-theme-spinner- \
    gnome-shell-extension-appindicator- \
    gnome-shell-extension-dash-to-panel- \
    gnome-shell-extension-desktop-icons-ng- \
    ubuntu-wallpapers- \
    ubuntu-advantage-desktop-daemon- \
    ubuntu-wallpapers-resolute- \
    --install-recommends

sudo apt reinstall -y base-files

# Update dconf settings to apply AnduinOS defaults
sudo dconf update
dconf reset -f /org/gnome/
```

## Configuration

Package inputs are declared in each directory's `.aosproj`: package identity/version, architectures/suites, dependencies/conflicts/replacements, payload paths, maintainer hooks and build/test profiles. Preserve the full definitions and bump the package version when payload or dependency metadata changes.

- `.gitignore` at the repository root controls generated output; directory roles are described in Usage.
- [nuget.config](nuget.config) configures package restore for the SDK/toolchain; use the existing approved build environment for internal CI.
- [.gitlab-ci.yml](.gitlab-ci.yml) and `.gitlab/ci/` declare common gates, package ordering and release/validation behavior. Keep `needs` consistent with internal package dependencies and all mandatory gates.
- `download.sh`, build scripts and package assets hold package-specific upstream version/commit/configuration values. The monthly manual above retains their full examples and update steps.
- APKG's `--source`, `--profile`, `--all` and `--skip-existing` options select repository, test/build scope and publication preflight behavior as described in the existing development guide and commands below. They do not replace package versioning.

## Development

<a name="build"></a>
Each package is built via the GitLab CI pipeline (`.gitlab-ci.yml`). Packages use the `Aiursoft.Apkg.Sdk` and can be built locally with:

```
apkg build --all
```

Each package owns its source, tests and build helpers. Run package tests with
`apkg test --profile anduinos-package-release-test`; do not place package tests at the repository root or add
package-specific policy to `lib/`. Shared helpers must be genuinely generic.

CI uses one common package recipe: merge requests and non-release branches build
all targets; `master` and `prod` deploy with `--all --skip-existing`. When
preflight confirms that every requested target version is already published,
the build is skipped, but the independent `lint-all` and `test-all` gates still
run before every package job. `--skip-duplicate` only
skips duplicate uploads after building and is not a substitute. Bump
`PackageVersion` when changing package content or dependency metadata.
Package `needs` include both internal dependencies and all mandatory gates.
See [DEV_GUIDE.md](DEV_GUIDE.md) for profile selection and the current workflow.
For a new OS point release, follow the
[selective version-bump checklist](DEV_GUIDE.md#preparing-a-new-anduinos-release).

<a name="tldr-what-needs-manual-effort-vs-what-auto-builds"></a>
**TL;DR: What needs manual effort vs what auto-builds**

| Category | Packages | Monthly action |
|---|---|---|
| 🔧 **Manual — update commit/version** | Apkg client, Fluent GTK (+ GDM wallpaper), Fluent icon, ALSA UCM (within `MAX_UCM_SYNTAX`), Firmware SOF, Xbox Driver (`xpadneo`), plus low-frequency `uresourced`/`lvgl` & pinned-ID DING extensions | Check upstream, edit `download.sh`/`build.*`, bump `.aosproj` |
| 🤖 **Auto — CI resolves at build time** | 13 GNOME Shell extensions (`resolve-gnome-ext.py`) | Verify `lib/gnome-versions.sh`; bump package versions when publishing updated upstream extensions |
| 🤖 **Auto — pulls latest upstream .deb** | `base-files`, `plymouth-anduinos`, `anduinos-software-properties-common`, `firefox-anduinos` | Verify mirrors and confirm `prod` (`packages.anduinos.com`) is promoted so Firefox stays current |
| 🤖 **Auto — metapackages** | `anduinos-desktop`, `anduinos-theme`, `anduinos-desktop-core`, etc. | Bump `<PackageVersion>` and run CI only when the dependency list changes |
| ⏸️ **On-demand only (not monthly)** | `carapace-bin` (`anduinos-bash-guess-command`), GGUF/Whisper weights (`anduinos-why-ai`, `anduinos-whisper-worker`) | Keep pinned; refresh only when deliberately updating the corpus or model |

**Bottom line:** Check the pinned upstreams, DING zip IDs, GNOME version map, and `prod` Firefox freshness monthly. Any changed package needs a higher `<PackageVersion>` before CI publishes it; unchanged published versions are skipped.

**Upstream-override retirement & reuse policy:** Prefer reusing actively maintained Debian/Ubuntu packages directly (e.g., `steam-devices`, `gamemode`) instead of maintaining duplicate wrappers. Among existing hardware overrides:
- **`alsa-ucm-conf-anduinos` & `firmware-sof-anduinos` — retired starting with Ubuntu 27.04 (next suite after `stonking-addon`):** Do **not** publish either package to 27.04 or any newer suite (`TargetSuites` stays frozen at `noble-addon resolute-addon stonking-addon`). In `anduinos-desktop-core`, the legacy `-anduinos` `Depends` and `Recommends` are already scoped strictly to `noble`/`resolute`/`stonking`, and its contract test (`test_desktop_core_contract.py`) requires any newer suite added to `TargetSuites` to depend on and recommend Ubuntu's official `alsa-ucm-conf` and `firmware-sof-signed` directly. When onboarding 27.04, also update `anduinos-driver-center` (`src/anduinos_driver_center/core.py` and `scripts/driver-helper`) to accept and install the official upstream audio packages. On legacy suites, continue refreshing `firmware-sof-anduinos` monthly while Ubuntu 26.04 LTS stays frozen on `2025.12`, and re-evaluate in **2027-04** whether 26.04 LTS SRUs also allow retiring `alsa-ucm-conf-anduinos` on legacy suites.
- **`anduinos-xbox-controller-driver` (`xpadneo`):** Keep while Ubuntu 26.04 LTS lacks `xpadneo-dkms`, and re-evaluate upstream `xpadneo-dkms` (introduced in 26.10) alongside the **2027-04** review.

---

The root README is repository documentation, not a package payload. Changes to package-owned README files that are included by `.aosproj` are payload changes and follow the package-version rule. Use the existing per-package test profiles rather than executing installation or conversion snippets on the development host.

## Documentation

- [Package development guide](DEV_GUIDE.md): package ownership, build/test profiles and point-release preparation.
- [Contribution instructions](CONTRIBUTING.md): the existing project-specific development conventions.
- [Differences from Ubuntu](https://docs.anduinos.com/Differences-From-Ubuntu.html): technical reference of AnduinOS 2 behavioral departures from stock Ubuntu.
- [APKG packaging guide](https://docs.anduinos.com/Apkg/Introduction.html) & [APKG source repository](https://github.com/AiursoftWeb/Apkg): `.aosproj` packaging SDK, CLI, and APT repository server.
- [AnduinOS-2 ISO builder](https://github.com/AiursoftWeb/AnduinOS-2): declarative live/install ISO assembly and QEMU acceptance testing.
- Community: [GitHub Discussions](https://github.com/Anduin2017/AnduinOS/discussions) · [Discord](https://discord.gg/YGBzvmyBrR) · [Reddit](https://reddit.com/r/AnduinOS/)

## How to contribute

There are many ways to contribute to the project: logging bugs, submitting pull requests, reporting issues, and creating suggestions.

Even if you have push rights on the repository, you should create a personal fork and create feature branches there when you need them. This keeps the main repository clean and your workflow cruft out of sight.

We're also interested in your feedback on the future of this project. You can submit a suggestion or feature request through the issue tracker. To make this process more effective, we're asking that these include more information to help define them more clearly.



## License

AnduinOS-authored code and packaging recipes in this repository are licensed under [GPL-3.0](LICENSE), unless stated otherwise in a package directory. Third-party upstream software, redistributable binary hardware firmware (such as `firmware-sof-anduinos`), and Pro artwork assets (see [anduinos-wallpapers-pro/COPYRIGHT](anduinos-wallpapers-pro/COPYRIGHT)) remain subject to their respective licenses.
