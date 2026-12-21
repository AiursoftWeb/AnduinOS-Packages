# anduinos-game-devices-udev

Universal game controller udev rules for AnduinOS, packaged from the upstream MIT-licensed [fabiscafe/game-devices-udev](https://codeberg.org/fabiscafe/game-devices-udev) project.

## Pinned Upstream Source

- **Upstream repository:** `https://codeberg.org/fabiscafe/game-devices-udev`
- **Pinned release:** `1.1` (2026-10-10)
- **Archive URL:** `https://codeberg.org/fabiscafe/game-devices-udev/archive/1.1.tar.gz`
- **Archive SHA-256:** `56527bb4f6f33563c8879f0ba140a9baacf282bf6481b22737b04998dbe7f7af`
- **License:** MIT (`Copyright (c) 2017-2026 Fabian Bornschein`)

## What This Package Installs

- 26 vendor rule files under `/usr/lib/udev/rules.d/71-*-gdu.rules` granting local console session access (`MODE="0660", TAG+="uaccess"`) to raw HID / USB nodes for PlayStation (DualShock 3/4, DualSense, DualSense Edge), Nintendo (Switch Pro, Joy-Con L/R, GameCube adapter, Switch 2), 8BitDo, Valve (Steam Controller, Steam Deck, VR), Microsoft, Logitech, Razer, HORI, PowerA, PDP, Thrustmaster, VKB, HTC, Bigscreen, and more.
- `/usr/lib/udev/rules.d/71-uinput-dev-early-creation.rules` granting `TAG+="uaccess"` and `OPTIONS+="static_node=uinput"` on `/dev/uinput` so Steam Input, Steam Remote Play, and Flatpak Steam (`com.valvesoftware.Steam`) work out of the box without prompting users to install `steam-devices` via `apt`.
- `IIO_SENSOR_PROXY_TYPE=""` on Nintendo Switch Pro IMU nodes so controller motion sensors do not trigger unwanted GNOME desktop screen auto-rotation.
- `/usr/share/doc/anduinos-game-devices-udev/LICENSE`

## Design and Safety Boundaries

- **Zero background daemons, zero kernel modules, zero Secure Boot signing requirements.**
- **Zero package conflicts:** Rule filenames (`71-*-gdu.rules`, `71-uinput-dev-early-creation.rules`) do not overlap with Ubuntu's `steam-devices` (`60-steam-input.rules`, `60-steam-vr.rules`), Valve's `steam-launcher`, or `anduinos-xbox-controller-driver`.
- **Clean opt-out and one-click restore:** Recommended (not hard-required) by `anduinos-desktop` and `anduinos-xbox-controller-driver`. Users who prefer not to expose `/dev/uinput` or controller `hidraw` devices to active console sessions can remove it cleanly with `sudo apt remove anduinos-game-devices-udev` and reinstall it later either via `apt` or from **Driver Center → Xbox Controller**.
