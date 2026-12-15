# Desktop Icons NG (GTK 4 on Resolute/Stonking)

This package is one half of AnduinOS's **long-term dual-maintained** Desktop
Icons NG (`ding@rastersoft.com`) pair alongside the GTK 3 package
([`gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos`](../gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos/README.md)).

On Resolute (GNOME 50) and Stonking (GNOME 51), it pins GNOME Extensions
release 105 (GTK 4, verified by SHA-256 at build time) with AnduinOS Wayland
and D-Bus stability patches applied. Stonking additionally appends an
`Appearance Settings` entry (`anduinos-appearance.desktop`, localized into all
28 official non-source languages in `ding.mo`) at the bottom of the desktop
context menu. On Noble (GNOME 46), it pins release 85 (GTK 3).

## Maintenance and Suite Policy

- **Long-term dual maintenance:** Both the GTK 4 and GTK 3 DING packages are
  maintained long-term. Bugs reported on either variant are investigated and
  fixed; neither variant is abandoned or force-replaced on existing systems.
- **Suite defaults:** Stonking (AnduinOS 2.1.x / GNOME 51) defaults to this
  GTK 4 package as the long-term forward path. Fresh Noble and Resolute
  (AnduinOS 2.0.x) installs default to
  `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` due to historical
  GTK 4 regressions on Resolute.
- **Upgrade preservation:** `anduinos-gnome-extensions` declares the two
  packages as `|` `Recommends` alternatives, so ordinary `apt upgrade`
  preserves whichever variant a user already has installed (for example,
  existing Resolute 2.0.0–2.0.3 systems that shipped this GTK 4 package stay on
  GTK 4 unless the user switches explicitly).

## Switching Variants

Both packages own the same system extension path and desktop settings, so
Debian `Conflicts` and `Replaces` make APT cleanly swap one for the other.

Install or switch to the GTK 4 package:

```sh
sudo apt install gnome-shell-extension-desktop-icons-ng-anduinos
```

Switch to the GTK 3 package:

```sh
sudo apt install gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos
```

Log out and back in after switching versions. A separately installed copy in
`~/.local/share/gnome-shell/extensions/ding@rastersoft.com` takes precedence
over either system package and must be removed or moved out of that directory
to test the selected package.
