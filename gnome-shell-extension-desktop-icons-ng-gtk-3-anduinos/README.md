# Desktop Icons NG v85 (GTK 3 — Legacy Suites Only)

This package is the legacy GTK 3 half of AnduinOS's Desktop Icons NG
(`ding@rastersoft.com`) pair alongside the forward GTK 4 package
([`gnome-shell-extension-desktop-icons-ng-anduinos`](../gnome-shell-extension-desktop-icons-ng-anduinos/README.md)).

It pins GNOME Extensions release 85 of `ding@rastersoft.com` (verified by
SHA-256 at build time) for Noble (GNOME 46), Resolute (GNOME 50), and Stonking
(GNOME 51, with `metadata.json` compatibility extended and AnduinOS patches
applied).

## Maintenance and Suite Policy

- **Legacy-suite support (Noble / Resolute / Stonking):** This GTK 3 package
  remains maintained for existing 2.0 / 2.1 systems on `noble-addon`,
  `resolute-addon`, and `stonking-addon`. Bugs reported on supported legacy
  suites continue to be investigated and fixed without force-migrating existing
  users.
- **Retired for Ubuntu 27.04+ (post-Stonking):** Do **not** add Ubuntu 27.04 or
  any later suite to `TargetSuites`. Newer suites ship only the GTK 4 package
  (`gnome-shell-extension-desktop-icons-ng-anduinos`) via
  `anduinos-gnome-extensions`.
- **Suite defaults:** Fresh Noble and Resolute (AnduinOS 2.0.x) installs
  default to this GTK 3 package because the GTK 4 rewrite suffered regressions
  on Resolute. Stonking (AnduinOS 2.1.x / GNOME 51) defaults to the GTK 4
  package as the forward path.
- **Upgrade preservation:** On legacy suites, `anduinos-gnome-extensions`
  declares the two packages as `|` `Recommends` alternatives, so ordinary
  `apt upgrade` preserves whichever variant a user already has installed instead
  of forcing a swap.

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
