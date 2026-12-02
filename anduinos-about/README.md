# AnduinOS License Client & About AnduinOS (`aosver`)

Shared offline verification, hardware identity probing, activation client, and the **About AnduinOS** (`aosver`) GTK4/libadwaita system version window for AnduinOS 2 and AnduinOS 2 Pro.

## Architecture Principles

- **Zero background services**: no daemon, no boot service, no setuid binary, no `/run` cache, and no desktop watermark.
- **Static files in `/etc/anduinos/` (`0755 root:root`)**:
  - `/etc/anduinos/pro-edition` (`0644`): Pro edition marker file.
  - `/etc/anduinos/license-unsigned.bin` (`0600 root:root`): saved activation code from offline installation or end-of-install fallback; removed automatically once online activation succeeds.
  - `/etc/anduinos/license-signed.json` (`0644`): permanent offline Ed25519-signed license envelope verified against `/usr/share/anduinos/pro-public.key`.
- **Dual-layer offline verification**:
  - Unprivileged browsing (`aosver`, Driver Center overview) verifies Ed25519 signature + `product_edition` + world-readable (`0444`) `board_model_hash` without triggering Polkit.
  - Privileged operations (Driver Center Pro mutations, activation) verify exact `hw_fingerprint_hash` 100% offline.
- **About AnduinOS (`aosver`)**: intentionally excluded from the Start Menu application list and launched via `aosver` or from the top-right menu of AnduinOS Control Panel (**About AnduinOS**).
