# AnduinOS GRUB

`apkg build --all` produces separate amd64 and arm64 packages from one recipe.
Use apkg 10.0.72 or newer. Stonking requires its SHA-512-only repository input
support; older clients can build Resolute but cannot resolve Stonking indexes.
On an amd64 or arm64 Linux build host, apkg fetches the latest Ubuntu binaries
from the mapped suite, updates and security pockets, with archive signature and
package hash verification. Install `ubuntu-keyring`, `dpkg`, Python 3 and the
runtime libraries required by that suite's native `grub-mkimage` on the builder.
No Docker, chroot, root privileges or execution of foreign binaries is required.

Both native tool payloads are build inputs. The build runs the host's
`grub-mkimage` but packages only the target's tools. It retains Ubuntu's tools,
configuration, themes, kernel hooks and target modules; only amd64 includes
BIOS modules. Tools and EFI modules come from Ubuntu's separate `grub2` and
`grub2-unsigned` source packages: packaging revisions may differ, but a GRUB
release mismatch fails the build. Host runtime incompatibility also fails;
there is no silent fallback to an arbitrary installed tool.

## Dual-bootloader coexistence and Live media

`anduinos-grub` is **never** the only bootloader present across AnduinOS
deployments, and other packages must never assume it is installed:

- **Users who already switched (or new installs with `anduinos-grub`):** Run
  `anduinos-grub` in place of Ubuntu's GRUB packages (enabled via `Provides` /
  `Conflicts` / `Replaces`) to gain disk unlock, verified recovery, and unified
  boot timeout policy.
- **Legacy and upgrading users on Ubuntu upstream GRUB:** Users upgrading from
  earlier AnduinOS versions who have not switched in Secure Boot Status stay on
  Ubuntu's upstream `grub2-common` + `grub-efi-*-signed` / `grub-pc`. Normal
  `apt upgrade` operations must continue to work cleanly on those systems, and
  users must remain able to upgrade into `anduinos-grub` later if they choose.
- **Installation / Live USB media:** The Live/Installer USB EFI boot chain
  deliberately uses Ubuntu's upstream Microsoft-signed `shim-signed` and
  `grub-efi-*-signed` (`AnduinOS-2/build.sh`) so machines with Secure Boot
  enabled can boot reliably on first power-on before any machine-local MOK key
  exists.

Because `anduinos-grub` conflicts with Ubuntu's `grub2-common` / `grub-common`
/ `grub-efi-*`, general desktop and system packages (such as
`anduinos-control-panel`, `anduinos-driver-center`, and
`anduinos-installer-beta`) must depend on `grub2-common` (not `anduinos-grub`),
use `Breaks: anduinos-grub (<< ...)` when enforcing minimum compatible versions,
and probe `/usr/lib/python3/dist-packages/anduinos_boot_policy.py` at runtime
with graceful fallback for Ubuntu upstream GRUB. See
[DEV_GUIDE.md](../DEV_GUIDE.md#dual-bootloader-compatibility-anduinos-grub-and-ubuntu-upstream-grub)
for the full repository policy.

The build also packages `/usr/lib/python3/dist-packages/anduinos_boot_policy.py`
and patches `00_header`, `30_os-prober`, `grub-mkconfig`, and
`/usr/share/grub/default/grub` so boot timeout and recovery semantics have one
owner. `grub-mkconfig` finalizes the policy block from the actually generated
menu entries before `grub-script-check`, probes the target output directory's
backing device (derived from `-o <grub.cfg>`, falling back to
`${ANDUINOS_GRUBDIR:-/boot/grub}`) for read-only storage (`btrfs`, `cryptodisk`,
`diskfilter`, `lvm`) instead of assuming environment-block writes succeed,
replays existing `30_os-prober` entries during cache-only refreshes
(`ANDUINOS_OS_PROBER_CACHE_ONLY=1` or `no-os-prober`), honors declarative
driver safety constraints (`ANDUINOS_BOOT_SAFETY_MIN_TIMEOUT`,
`ANDUINOS_BOOT_SAFETY_REQUIRE_MENU`), and preserves ambiguous legacy `0s`
Control Panel wait behavior as `legacy-pending` until confirmed. On live hosts
(skipping virtual/chroot build roots such as ISO builders), `postinst` runs
`anduinos_boot_policy.py migrate-system`, which wraps legacy installer timeout
overrides (`11_anduinos_display`, `42_anduinos_windows`, `43_anduinos_linux`)
behind a runtime guard on `anduinos_boot_policy.py` so switching back to Ubuntu
upstream GRUB remains reversible. See [ARCHITECTURE.md](./ARCHITECTURE.md) for
the full boot policy architecture, priority matrix, environment variable
contract, and upstream GRUB invariants.

`assemble-efi.py` reads the matching official unsigned EFI's module list,
font and SBAT, adds Btrfs/LUKS2/Argon2 plus OpenPGP/hashsum verification
modules (`pgp`, `hashsum`, `sleep`), embeds the pinned `anduinos-re-env`
ESRP Sign public key into `(memdisk)/anduinos-recovery/re-signing-key.gpg`,
and assembles our unsigned EFI.
All upstream SBAT revocation identities are preserved, with `grub.anduinos`
added. Shim verification is not disabled. Missing modules, unexpected binary
layouts or lost output metadata fail the build instead of reducing features.

## Disk unlock page and Recovery Environment verification

New encrypted installations can call the embedded `anduinos_unlock` function
with the outer LUKS UUID, inner filesystem UUID and GRUB directory. The installer
and Secure Boot toolkit verify these same identities. New encrypted Btrfs
installations may additionally supply their bound recovery volume UUID. If the
installed menu is missing, GRUB opens its MOK-signed fallback recovery menu
from `(memdisk)/anduinos-unlock/recovery-menu.cfg` rather than executing an
unsigned configfile from the public recovery partition. Both the installed
recovery entry and the fallback menu call `anduinos_verify_recovery`, which
verifies `SHA256SUMS.sig` against `(memdisk)/anduinos-recovery/re-signing-key.gpg`
via `verify_detached` and verifies `vmlinuz` and `initrd.img` via `hashsum --hash sha256 --check`
before loading them. This adds no firmware boot entry. Existing three-argument
and Ubuntu stubs remain supported; plain installations retain their original
startup path.

The page uses GRUB's existing graphical theme and native password reader. It
accepts a disk password or emergency recovery key, keeps input hidden, supports Backspace
and retries unsuccessful input. Successful unlock loads the installed system's
existing GRUB menu. Before loading it, the page releases its graphical terminal
so the installed menu applies the configured resolution, font and theme. It
does not copy that menu into the ESP or draw a second desktop. Graphics failure
retains a text prompt; configured serial output is preserved. The native prompt still shows the volume identity and has no bullets.

Artwork and small ASCII fonts ship inside the EFI, available before decrypting
`/boot`. The native `grub-fstest` from the existing tools input extracts Ubuntu's
Unicode font unchanged. The build puts it, the pinned RE signing public key,
and the UI resources in a tar memdisk; the tar filesystem module is embedded too.
`unlock/render.py` regenerates artwork only when changing the design, using
existing `ffmpeg` and `grub-mkfont` tools; it is not run when building a package.
DejaVu's license ships in the package.

On amd64 the EFI additionally embeds the default German, French, British
English, and Italian keymaps built from Ubuntu's verified `console-setup` and
`xkb-data` inputs. The installer carries over a supported layout. Driver Center
can change the saved choice without changing the disk password. At startup,
press Esc to confirm that GRUB can receive keys through its native PC keyboard
driver. The firmware keyboard remains available from the menu and automatically
resumes if the confirmation times out. ARM64 and keyboards serviced only by
firmware use the firmware layout. The password prompt identifies which layout
is active. EFI firmware keeps control of USB host controllers.

This component does not open the release installer's encryption controls or
implement encrypted Recovery Environment support; those have separate gates.
The old pinned Docker/source/SBAT recipe has been removed (recoverable in Git).

`manifest.json`, `sbat.csv` and `modules.txt` ship in
`/usr/share/doc/anduinos-grub`. These record the actual build inputs; they are
not lock files. The AnduinOS package revision is maintained independently of
Ubuntu's version. Rebuilding with new inputs still requires a new package
revision before publishing an update.

This package owns the GRUB tools and platform modules it replaces. It ships no
private key and never generates a shared signing identity. The Secure Boot
toolkit signs the pristine package image with the machine's unified certificate
and deploys it together with the official shim from `anduinos-shim-signed`.

The toolkit now shares signing/deployment between amd64 and arm64, and the
grub-multi-install hook accepts only the native EFI target. This package requires
the toolkit revision carrying that support. ARM64 installer/ISO integration
and Secure Boot positive/negative boot qualification are subsequent milestones;
static module and deployment tests do not establish firmware boot correctness.

## Phase-one acceptance

From the repository root:

```sh
apkg build --path anduinos-grub --all
apkg build --path anduinos-shim-signed --all
apkg test --path anduinos-grub --profile anduinos-package-release-test
python3 anduinos-grub/tests/check_packages.py
```

Verified on 2026-10-16 with apkg 10.0.65:

- All four amd64/arm64 GRUB/shim debs built on the amd64 Linux host.
- Seven source unit tests and both real-package checks passed (each package
  check covers both architectures). Payload tools match the target ISA;
  BIOS modules occur only in amd64. Official shim/MokManager bytes are unchanged.
- Reassembled EFI contains 127 modules on amd64 and 123 on arm64, including
  Btrfs, LUKS2, Argon2 and peimage. Outputs are unsigned; upstream SBAT, font
  memdisk and the AnduinOS bootstrap config are checked during assembly.
- The fetched ARM64 tool was also executed through the host's existing QEMU
  user emulation with isolated ARM runtime libraries. It produced BOTH target
  EFI images byte-identical to those built by the AMD64 tool. This is not a
  claim of a full native ARM64-host apkg run or a Secure Boot guest boot test.
- Subsequently built all four packages natively on the Resolute ARM64 GX10.
  Both source/artifact test groups passed. Its two GRUB EFI images are
  byte-identical to the AMD64 host's outputs. See the GX10 validation snapshot's
  `packages.log` and `README.md` under
  `/home/anduin/Source/Builds/anduinos-arm-validation-20261016` on that machine.
- No packages were installed, no ESP/MOK state changed, and nothing published.

That acceptance record covers phase one, before native deployment support was
added. The toolkit README documents phase two and its remaining guest boot gates.
