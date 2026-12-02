# anduinos-license-client

Shared Python library, CLI (`anduinos-license`), and narrow Polkit helpers for
AnduinOS Pro activation and offline license verification.

Used by:

- `anduinos-installer-beta` (4-case online/offline installer activation and
  writing `/target/etc/anduinos/license.json` on online activation)
- `anduinos-driver-center` (offline verification of `/etc/anduinos/license.json`
  and online Pro activation on installed systems)

## Security and Data-Safety Guarantees

- Offline verification uses Ed25519 via OpenSSL 3.x against pinned public keys
  with zero external Python dependencies.
- `hardware-probe` reads DMI / device-tree identifiers as root and outputs only
  SHA-256 hashes plus the motherboard model name; raw serial numbers and UUIDs
  never leave the probe.
- `license-helper` verifies the Ed25519 signature before atomically writing
  `/etc/anduinos/license.json` (`0644`).
- Activation state never blocks OS boot, LUKS disk unlock, or data recovery.
