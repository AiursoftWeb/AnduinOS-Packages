# Desktop Icons NG (GTK 4 on Resolute/Stonking and Ubuntu 27.04+)

This package is the forward GTK 4 Desktop Icons NG (`ding@rastersoft.com`)
package. On legacy suites (`noble`, `resolute`, `stonking`) it coexists as an
alternative with the GTK 3 package
([`gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos`](../gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos/README.md));
starting with Ubuntu 27.04+, this package is the sole DING package shipped by
AnduinOS.

On Resolute (GNOME 50) and Stonking (GNOME 51), it pins GNOME Extensions
release 105 (GTK 4, verified by SHA-256 at build time) with AnduinOS Wayland
and D-Bus stability patches applied. Stonking additionally appends an
`Appearance Settings` entry (`anduinos-appearance.desktop`, localized into all
28 official non-source languages in `ding.mo`) at the bottom of the desktop
context menu. On Noble (GNOME 46), it pins release 85 (GTK 3).

## Maintenance and Suite Policy

- **Forward path (sole DING package on Ubuntu 27.04+):** Stonking
  (AnduinOS 2.1.x / GNOME 51) defaults to this GTK 4 package, and Ubuntu 27.04+
  retires `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` completely for
  new suites.
- **Legacy-suite coexistence (`noble` / `resolute` / `stonking`):** Fresh Noble
  and Resolute (AnduinOS 2.0.x) installs keep defaulting to
  `gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` due to historical
  GTK 4 regressions on Resolute, and existing 2.0 / 2.1 systems are never
  force-replaced.
- **Upgrade preservation:** On legacy suites, `anduinos-gnome-extensions`
  declares the two packages as `|` `Recommends` alternatives, so ordinary
  `apt upgrade` preserves whichever variant a user already has installed (for
  example, existing Resolute 2.0.0–2.0.3 systems that shipped this GTK 4 package
  stay on GTK 4 unless the user switches explicitly).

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
