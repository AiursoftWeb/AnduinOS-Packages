# Desktop Icons NG v85 (GTK 3)

This package is one half of AnduinOS's **long-term dual-maintained** Desktop
Icons NG (`ding@rastersoft.com`) pair alongside the GTK 4 package
([`gnome-shell-extension-desktop-icons-ng-anduinos`](../gnome-shell-extension-desktop-icons-ng-anduinos/README.md)).

It pins GNOME Extensions release 85 of `ding@rastersoft.com` (verified by
SHA-256 at build time) for Noble (GNOME 46), Resolute (GNOME 50), and Stonking
(GNOME 51, with `metadata.json` compatibility extended and AnduinOS patches
applied).

## Maintenance and Suite Policy

- **Long-term dual maintenance:** Both the GTK 3 and GTK 4 DING packages are
  maintained long-term. Bugs reported on either variant are investigated and
  fixed; do not retire this package or force-migrate existing users.
- **Suite defaults:** Fresh Noble and Resolute (AnduinOS 2.0.x) installs
  default to this GTK 3 package because the GTK 4 rewrite suffered severe
  regressions on Resolute. Stonking (AnduinOS 2.1.x / GNOME 51) defaults to the
  GTK 4 package as the long-term forward path.
- **Upgrade preservation:** `anduinos-gnome-extensions` declares the two
  packages as `|` `Recommends` alternatives, so ordinary `apt upgrade`
  preserves whichever variant a user already has installed instead of forcing a
  swap.

## Switching Variants

Both packages own the same system extension path and desktop settings, so
Debian `Conflicts` and `Replaces` make APT cleanly swap one for the other.

Install or switch to the GTK 3 package:

```sh
sudo apt install gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos
```

Switch to the GTK 4 package:

```sh
sudo apt install gnome-shell-extension-desktop-icons-ng-anduinos
```

Log out and back in after switching versions. A separately installed copy in
`~/.local/share/gnome-shell/extensions/ding@rastersoft.com` takes precedence
over either system package and must be removed or moved out of that directory
to test the selected package.
