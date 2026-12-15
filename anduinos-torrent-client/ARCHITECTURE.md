# AnduinOS Torrent Client — Architecture & Design

- **Project**: `anduinos-torrent-client`
- **App ID**: `com.anduinos.TorrentClient`
- **License**: `GPL-3.0-or-later`
- **Target Suites**: `resolute-addon` (AnduinOS 2.0), `stonking-addon` (AnduinOS 2.1) (`amd64` / `arm64`)
- **Runtime Baseline**: `gtk4 >= 4.16`, `libadwaita >= 1.6`, `libtorrent-rasterbar >= 2.0`

---

## 1. Core Principles

1. **Single Process, Predictable Lifecycle**:
   - No external `transmission-daemon` or background systemd service.
   - `libtorrent::session` runs on a dedicated engine worker thread initialized inside `ApplicationImpl::startup()` so secondary single-instance invocations forwarding `.torrent`/`magnet:` files exit cleanly without opening a second session or touching `resume/`.
   - Initial speed limits and proxy settings are passed directly into `lt::settings_pack` before session creation and resume-file loading to avoid any startup proxy bypass window.
   - On window close (`close-request`), the app consults GSettings `close-behavior` (`ask` | `background` | `quit`).
   - Background mode holds the `GApplication` via `gio::ApplicationHoldGuard`, exposes a StatusNotifierItem (`org.kde.StatusNotifierItem` + `com.canonical.dbusmenu`) tray icon, and requests XDG Background Portal (`ashpd`) permission.
   - `Ctrl+Q`, menu/tray **Quit**, and `SIGINT`/`SIGTERM` (handled via `glib::unix_signal_add_local`) perform a clean shutdown (`pause()` -> `save_resume_data` -> wait flush -> exit).

2. **Clean Separation of Engine and UI**:
   - `crates/engine`: Rust crate wrapping `libtorrent-rasterbar` 2.0 via `cxx` (C++20). Exposes a safe, thread-isolated command/event API with immutable state snapshots, lossy UTF-8 FFI conversion for untrusted peer/tracker/torrent metadata, and async-safe redownload queueing.
   - `crates/app`: Pure Rust GTK4 + libadwaita + Blueprint UI consuming engine snapshots through `async-channel` on `glib::MainContext`.

---

## 2. Package Layout

```text
anduinos-torrent-client/
├── anduinos-torrent-client.aosproj    # APKG package definition & test profiles
├── build.sh                           # amd64/arm64 Cargo + Blueprint + locale + notices build
├── compile-locales.sh                 # .po -> .mo compilation for 28 locales
├── Cargo.toml / Cargo.lock            # Rust workspace (edition 2024)
├── rust-toolchain.toml
├── data/
│   ├── com.anduinos.TorrentClient.desktop
│   ├── com.anduinos.TorrentClient.gschema.xml
│   └── com.anduinos.TorrentClient.svg
├── po/                                # .pot template + 28 official language .po catalogs
├── screenshots/                       # AppStream screenshots
├── tests/                             # Package source & third-party notice tests
└── crates/
    ├── engine/                        # libtorrent-rasterbar via cxx
    │   ├── build.rs
    │   ├── include/engine_bridge.hpp
    │   ├── cxx/engine_bridge.cpp
    │   └── src/{lib.rs, bridge.rs, types.rs}
    └── app/                           # GTK4 + libadwaita UI
        ├── build.rs                   # blueprint-compiler + glib-compile-resources
        └── src/
            ├── main.rs
            ├── application.rs         # Single-instance startup, open(), Portal, Notifications
            ├── config.rs              # GSettings & SessionConfig loader
            ├── format.rs              # Byte/speed/ETA/percent formatters
            ├── geoip.rs               # Offline GeoIP legacy .dat v4/v6 reader
            ├── i18n.rs                # gettext initialization and template formatting
            ├── tray.rs                # StatusNotifierItem + DBusMenu over zbus
            ├── window.rs              # DragOverlay, Navigation Sidebar, ListView, SplitView
            ├── model/torrent_object.rs
            ├── widgets/
            │   ├── add_dialog.rs
            │   ├── drag_overlay.rs
            │   ├── inspector_view.rs
            │   ├── piece_map.rs
            │   ├── preferences_dialog.rs
            │   └── torrent_row.rs
            └── ui/
                ├── resources.gresource.xml
                ├── style.css
                └── *.blp
```

---

## 3. UI & Interaction Architecture (Amberol-Inspired)

- **Empty State**: `AdwStatusPage` with pill buttons (`Open Torrent File`, `Add Magnet Link`) wrapped in full-window `DragOverlay`.
- **Category Sidebar + Ambient Tinting**: Left `AdwOverlaySplitView` with live category telemetry (`All`, `Downloading`, `Seeding`, `Completed`, `Stalled`, `Paused`) and optional directional ambient tinting (`dynamic-tinting`).
- **List Rendering & Scoped Batch Mode**: `GtkListView` backed by `gio::ListStore` + `GtkFilterListModel` + `GtkSortListModel` using `GtkInscription` rows. Multi-select batch actions (`Select All`, `Resume`, `Pause`, `Remove`) operate strictly on the currently visible filtered list.
- **Right-Side Inspector**: `AdwOverlaySplitView` (`sidebar-position: end`) with `Overview` (custom `PieceMap`), `Files` (in-place priority & progress updates), `Trackers` (add/remove/reannounce with URL validation), and `Peers` (GeoIP flag + sorting).
- **Add Flow**: Auto-detects `magnet:?` in clipboard (case-insensitive), handles `.torrent` files and `magnet:` URLs via `GApplication::open()` and drag-and-drop, and lets the user choose save path, auto-seeding, and per-file selection.

---

## 4. Feature Scope & Persistence

- **Transfers**: Add `.torrent` / `magnet:` with file selection, Pause, Resume, Force Recheck, Force Reannounce, Redownload, Remove (optional delete local files), Global & Per-torrent DL/UL speed limits.
- **Network & Privacy**: Proxy configuration (`None` / `SOCKS5` / `HTTP`, host, port, optional username/password, proxy peer connections & hostname lookups; disables LSD/UPnP/NAT-PMP and enables anonymous mode when proxy is active).
- **Persistence**: `.resume`, `.torrent`, and `no_seed.list` stored in `$XDG_DATA_HOME/anduinos-torrent-client/resume/`; preferences in GSettings (`com.anduinos.TorrentClient`).
- **Explicitly Deferred**: WebUI, RSS feeds, built-in search plugins, torrent creator.
