# AnduinOS Torrent Client — Architecture & Design

- **Project**: `anduinos-torrent-client`
- **App ID**: `com.anduinos.TorrentClient`
- **License**: `GPL-3.0-or-later`
- **Target Baseline**: GNOME 51 / Ubuntu 26.10 (`gtk4 >= 4.16`, `libadwaita >= 1.6`, `libtorrent-rasterbar >= 2.0`), Flatpak-ready

---

## 1. Core Principles

1. **Single Process, Predictable Lifecycle**:
   - No external `transmission-daemon` or background systemd service.
   - `libtorrent::session` runs on a dedicated engine worker thread owned by the GTK application process.
   - On window close (`close-request`):
     - No active downloading/seeding tasks -> flush resume data and quit immediately.
     - Active tasks exist -> consult GSettings `close-behavior` (`ask` | `quit` | `background`).
     - When `ask`, present an `AdwAlertDialog` offering **Exit** vs **Run in Background** with a **"Remember my choice"** checkbox.
     - Background mode holds the `GApplication` via `gio::ApplicationHoldGuard` and registers with the XDG Background Portal (`ashpd`) so GNOME's Background Apps panel transparently displays and controls it.
     - `Ctrl+Q` / menu **Quit** always performs a clean shutdown (`pause()` -> `save_resume_data` -> wait flush -> exit).

2. **Clean Separation of Engine and UI**:
   - `crates/engine`: Rust crate wrapping `libtorrent-rasterbar` 2.0 via `cxx` (C++20). Exposes a safe, thread-isolated command/event API with immutable state snapshots.
   - `crates/app`: Pure Rust GTK4 + libadwaita + Blueprint UI consuming engine snapshots through `async-channel` on `glib::MainContext`.

---

## 2. Workspace Layout

```text
anduinos-torrent-client/
├── Cargo.toml                         # Rust workspace
├── meson.build                        # GNOME Meson build (Blueprint, GResource, GSchema, Cargo)
├── meson_options.txt                  # profile=default|development
├── com.anduinos.TorrentClient.json    # Flatpak manifest
├── data/
│   ├── com.anduinos.TorrentClient.desktop.in.in
│   ├── com.anduinos.TorrentClient.gschema.xml
│   ├── com.anduinos.TorrentClient.metainfo.xml.in.in
│   ├── com.anduinos.TorrentClient.service.in
│   └── icons/hicolor/scalable/apps/com.anduinos.TorrentClient.svg
└── crates/
    ├── engine/                        # libtorrent-rasterbar via cxx
    │   ├── build.rs
    │   ├── include/engine_bridge.hpp
    │   ├── cxx/engine_bridge.cpp
    │   └── src/{lib.rs, bridge.rs, types.rs}
    └── app/                           # GTK4 + libadwaita UI
        └── src/
            ├── main.rs
            ├── application.rs         # Single-instance, open() .torrent/magnet:, Portal, Notifications
            ├── window.rs              # DragOverlay, StatusPage, AdwOverlaySplitView, close dialog
            ├── model/torrent_object.rs
            ├── widgets/
            │   ├── drag_overlay.rs
            │   ├── torrent_row.rs
            │   ├── inspector_view.rs
            │   ├── piece_map.rs
            │   ├── add_dialog.rs
            │   └── preferences_dialog.rs
            └── ui/
                ├── resources.gresource.xml
                ├── style.css
                └── *.blp
```

---

## 3. UI & Interaction Architecture (Amberol-Inspired)

```text
+-----------------------------------------------------------------------------+
| [+]  [ All | Down | Seed | Done ]          [Search] [Sort] [Select] [Menu]  |
+-----------------------------------------+-----------------------------------+
|                                         |  Inspector (AdwOverlaySplitView)  |
|  Torrent List (GtkListView)             |  [Overview|Files|Trackers|Peers]  |
|                                         |                                   |
|  [Icon] Ubuntu-26.10.iso      [||] [📁] |  [Piece Map / Availability Bar]   |
|  [===========-----] 72% · 18.4 MB/s · 2m|  Status / Ratio / Save Path       |
|                                         |  Per-torrent DL / UL Speed Limit  |
|  [Icon] Blender-Studio.mkv    [▶]  [📁] |  ───────────────────────────────  |
|  [================] Seeding · ↑ 4.1MB/s |  Files: checkbox + priority       |
|                                         |  Trackers: URL, status, + / -     |
|                                         |  Peers: IP, client, %, ↓/↑ speed  |
+-----------------------------------------+-----------------------------------+
|  (On-demand ActionBar when Selection Mode is active: Select All/Pause/Del)  |
+-----------------------------------------------------------------------------+
```

- **Empty State**: `AdwStatusPage` with pill buttons (`Open Torrent File`, `Add Magnet Link`) wrapped in full-window `DragOverlay` (Amberol pattern).
- **High-FPS List Rendering**: `GtkListView` backed by `gio::ListStore` + `GtkFilterListModel` + `GtkSortListModel`; row labels use `GtkInscription` to avoid relayout jank during 1 Hz speed/progress updates.
- **Right-Side Inspector**: `AdwOverlaySplitView` (`sidebar-position: end`) with `AdwBreakpoint` (`max-width: 720sp`) collapsing it smoothly on narrow windows. Always accessible on click/selection, showing Overview (with custom `PieceMapWidget`), Files, Trackers, and Peers.
- **Add Flow**: Auto-detects `magnet:?` in clipboard, handles `.torrent` files and `magnet:` URLs from browser/file manager via `GApplication::open()`, fetches metadata live in an `AdwDialog`, lets the user choose save path and tick/untick files.

---

## 4. v1.0 Feature Scope

- **Transfers**: Add `.torrent` / `magnet:` with file selection, Pause, Resume, Force Recheck, Remove (with optional delete local files), Global & Per-torrent DL/UL speed limits.
- **Inspection**: Piece map, Overview stats, File list with skip/low/normal/high priorities, Tracker list (add/remove/status), Live Peer list (IP, client, progress, down/up speeds).
- **Navigation**: Status filter (All / Downloading / Seeding / Completed / Paused), instant search, sorting (Name, Added, Progress, Speed, Size, Ratio), on-demand multi-select batch bar.
- **System Integration**: Drag-and-drop overlay, clipboard magnet detection, desktop notification on completion (then automatically seeds), smart close confirmation + XDG Background Portal.
- **Network & Privacy**: Proxy configuration (`None` / `SOCKS5` / `HTTP`, host, port, optional username/password, proxy peer connections & hostname lookups).
- **Persistence**: `fastresume` & `.torrent` metadata stored in `$XDG_DATA_HOME/anduinos-torrent-client/resume/`; preferences in GSettings (`com.anduinos.TorrentClient`).
- **Explicitly Deferred (Post-v1)**: WebUI, RSS feeds, built-in search plugins, torrent creator.
