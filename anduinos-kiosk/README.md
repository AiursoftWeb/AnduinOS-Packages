# AnduinOS Kiosk Mode (`anduinos-kiosk`)

Declarative dual-state Kiosk Mode for **AnduinOS 2 Pro**.

## Overview

`anduinos-kiosk` turns any AnduinOS 2 Pro machine into a dedicated, unattended device — gaming handheld or simulator cockpit, Home Assistant / Grafana dashboard, storefront digital signage, or public terminal — without permanently mutating system or desktop configurations.

- **Single declarative switch** on the EFI System Partition (`kiosk-grubenv`): `anduinos_kiosk=1` projects a full Kiosk boot; `anduinos_kiosk=0` boots back into an untouched normal desktop with zero background processes.
- **Zero new Btrfs subvolumes**: reuses existing `/@root`, `/@home`, `/@log`, and `/.snapshots`.
- **Read-only root OverlayFS**: mounts a read-only golden snapshot (`/@snapshots/anduinos-kiosk/golden-root`) directly as `lowerdir` with RAM `tmpfs` for `/` and `/var/log`, while `/home` remains writable.
- **Non-mutating `DCONF_PROFILE` RAM overlay**: hides window buttons (`— □ ×`), inhibits AC idle sleep, and silences notifications without modifying `~/.config/dconf/user`.
- **Dedicated non-`sudo` account isolation**: strictly blocks `sudo`/admin accounts from Kiosk auto-login.
- **Always escapable**: press `Ctrl+Shift+F9` (evdev-level), open the `Kiosk Mode` app from the desktop, or choose the GRUB `Normal Desktop — Bypass Kiosk Once` entry for a single-boot return to your normal desktop.
