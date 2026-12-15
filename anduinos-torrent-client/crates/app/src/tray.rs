// SPDX-License-Identifier: GPL-3.0-or-later

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};

use async_channel::Sender;
use futures::StreamExt;
use gtk::gdk_pixbuf;
use log::{debug, warn};
use zbus::fdo::DBusProxy;
use zbus::object_server::SignalEmitter;
use zbus::zvariant::{ObjectPath, OwnedValue, Value};
use zbus::{interface, Connection};

use crate::i18n::i18n;

const APP_ICON_RESOURCE: &str =
    "/com/anduinos/TorrentClient/icons/scalable/apps/com.anduinos.TorrentClient.svg";

#[derive(Debug, Clone)]
pub enum TrayAction {
    ActivationToken(String),
    ToggleWindow,
    ResumeAll,
    PauseAll,
    Quit,
}

#[derive(Debug, Clone, Default)]
struct TrayTooltipState {
    description: String,
}

/// Converts a `gdk_pixbuf::Pixbuf` (RGBA8) into SNI ARGB32 (big-endian / network byte order).
fn pixbuf_to_sni_argb(pb: &gdk_pixbuf::Pixbuf) -> Option<(i32, i32, Vec<u8>)> {
    let w = pb.width();
    let h = pb.height();
    let stride = pb.rowstride() as usize;
    let n_channels = pb.n_channels() as usize;
    if w <= 0 || h <= 0 || pb.bits_per_sample() != 8 || (n_channels != 3 && n_channels != 4) {
        return None;
    }

    let pixel_bytes = pb.read_pixel_bytes();
    let pixels = pixel_bytes.as_ref();
    let mut out = vec![0u8; (w * h * 4) as usize];
    for y in 0..(h as usize) {
        let row_start = y * stride;
        let row_end = row_start.checked_add((w as usize).checked_mul(n_channels)?)?;
        if row_end > pixels.len() {
            return None;
        }
        for x in 0..(w as usize) {
            let src = row_start + x * n_channels;
            let dst = (y * (w as usize) + x) * 4;
            let r = pixels[src];
            let g = pixels[src + 1];
            let b = pixels[src + 2];
            let a = if n_channels == 4 { pixels[src + 3] } else { 255 };
            out[dst] = a;
            out[dst + 1] = r;
            out[dst + 2] = g;
            out[dst + 3] = b;
        }
    }
    Some((w, h, out))
}

/// Fallback procedural ARGB32 squircle + download arrow renderer if SVG loading is unavailable.
fn build_fallback_pixmap(size: i32) -> (i32, i32, Vec<u8>) {
    let mut data = vec![0u8; (size * size * 4) as usize];
    let s = size as f32;

    for y in 0..size {
        for x in 0..size {
            // Normalize to 24x24 virtual canvas
            let fx = (x as f32 + 0.5) * (24.0 / s);
            let fy = (y as f32 + 0.5) * (24.0 / s);

            let cx = (fx - 12.0).abs();
            let cy = (fy - 12.0).abs();
            let rx = (cx - 5.0).max(0.0);
            let ry = (cy - 5.0).max(0.0);
            let dist = (rx * rx + ry * ry).sqrt();
            if dist > 6.2 {
                continue;
            }
            let edge_alpha = ((6.2 - dist) * 2.0).clamp(0.0, 1.0);

            let t = (fx + fy) / 48.0;
            let mut r = (53.0 * (1.0 - t) + 26.0 * t) as u8;
            let mut g = (132.0 * (1.0 - t) + 95.0 * t) as u8;
            let mut b = (228.0 * (1.0 - t) + 180.0 * t) as u8;

            let in_shaft = (10.0..=14.0).contains(&fx) && (5.0..=13.0).contains(&fy);
            let in_head = (12.0..=17.0).contains(&fy) && (fx - 12.0).abs() <= (17.2 - fy) * 1.15;
            let in_bar = (6.5..=17.5).contains(&fx) && (18.2..=20.0).contains(&fy);

            if in_shaft || in_head || in_bar {
                r = 255;
                g = 255;
                b = 255;
            }

            let idx = ((y * size + x) * 4) as usize;
            data[idx] = (edge_alpha * 255.0) as u8;
            data[idx + 1] = r;
            data[idx + 2] = g;
            data[idx + 3] = b;
        }
    }

    (size, size, data)
}

/// Builds multi-resolution ARGB32 tray icon pixmaps (22x22 and 64x64, matching qBittorrent /
/// GNOME AppIndicator best practices for both 1x and HiDPI 2x panels).
fn build_tray_icon_pixmaps() -> Vec<(i32, i32, Vec<u8>)> {
    let mut pixmaps = Vec::with_capacity(2);
    for size in [22, 64] {
        let rendered = gdk_pixbuf::Pixbuf::from_resource_at_scale(
            APP_ICON_RESOURCE,
            size,
            size,
            true,
        )
        .ok()
        .and_then(|pb| pixbuf_to_sni_argb(&pb))
        .unwrap_or_else(|| build_fallback_pixmap(size));
        pixmaps.push(rendered);
    }
    pixmaps
}

struct StatusNotifierItem {
    tx: Sender<TrayAction>,
    pixmap: Vec<(i32, i32, Vec<u8>)>,
    tooltip: Arc<Mutex<TrayTooltipState>>,
}

#[interface(name = "org.kde.StatusNotifierItem")]
impl StatusNotifierItem {
    #[zbus(property)]
    fn category(&self) -> &str {
        "ApplicationStatus"
    }

    #[zbus(property)]
    fn id(&self) -> &str {
        "com.anduinos.TorrentClient"
    }

    #[zbus(property)]
    fn title(&self) -> String {
        i18n("Torrent Client")
    }

    #[zbus(property)]
    fn status(&self) -> &str {
        "Active"
    }

    #[zbus(property)]
    fn window_id(&self) -> i32 {
        0
    }

    #[zbus(property)]
    fn icon_theme_path(&self) -> &str {
        ""
    }

    #[zbus(property)]
    fn icon_name(&self) -> &str {
        ""
    }

    #[zbus(property)]
    fn icon_pixmap(&self) -> Vec<(i32, i32, Vec<u8>)> {
        self.pixmap.clone()
    }

    #[zbus(property)]
    fn overlay_icon_name(&self) -> &str {
        ""
    }

    #[zbus(property)]
    fn overlay_icon_pixmap(&self) -> Vec<(i32, i32, Vec<u8>)> {
        Vec::new()
    }

    #[zbus(property)]
    fn attention_icon_name(&self) -> &str {
        ""
    }

    #[zbus(property)]
    fn attention_icon_pixmap(&self) -> Vec<(i32, i32, Vec<u8>)> {
        Vec::new()
    }

    #[zbus(property)]
    fn attention_movie_name(&self) -> &str {
        ""
    }

    #[zbus(property)]
    fn tool_tip(&self) -> (String, Vec<(i32, i32, Vec<u8>)>, String, String) {
        let desc = self
            .tooltip
            .lock()
            .map(|t| t.description.clone())
            .unwrap_or_default();
        (
            String::new(),
            Vec::new(),
            i18n("Torrent Client"),
            desc,
        )
    }

    #[zbus(property)]
    fn item_is_menu(&self) -> bool {
        false
    }

    #[zbus(property)]
    fn menu(&self) -> ObjectPath<'static> {
        ObjectPath::from_static_str_unchecked("/MenuBar")
    }

    fn provide_xdg_activation_token(&self, token: &str) {
        if !token.is_empty() {
            let _ = self
                .tx
                .try_send(TrayAction::ActivationToken(token.to_string()));
        }
    }

    fn activate(&self, _x: i32, _y: i32) {
        let _ = self.tx.try_send(TrayAction::ToggleWindow);
    }

    fn secondary_activate(&self, _x: i32, _y: i32) {
        let _ = self.tx.try_send(TrayAction::ToggleWindow);
    }

    #[zbus(name = "XAyatanaSecondaryActivate")]
    fn x_ayatana_secondary_activate(&self, _timestamp: u32) {
        let _ = self.tx.try_send(TrayAction::ToggleWindow);
    }

    fn context_menu(&self, _x: i32, _y: i32) {}

    fn scroll(&self, _delta: i32, _orientation: &str) {}

    #[zbus(signal)]
    async fn new_title(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_icon(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_attention_icon(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_overlay_icon(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_menu(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_tool_tip(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn new_status(emitter: &SignalEmitter<'_>, status: &str) -> zbus::Result<()>;
}

struct DBusMenuState {
    window_visible: AtomicBool,
    revision: AtomicU32,
    dirty: AtomicBool,
}

struct DBusMenu {
    tx: Sender<TrayAction>,
    state: Arc<DBusMenuState>,
}

impl DBusMenu {
    fn toggle_label(&self) -> String {
        if self.state.window_visible.load(Ordering::Relaxed) {
            i18n("Hide Torrent Client")
        } else {
            i18n("Show Torrent Client")
        }
    }

    fn item_props(&self, id: i32) -> Option<HashMap<String, OwnedValue>> {
        let mut m = HashMap::new();
        match id {
            1 => {
                m.insert(
                    "label".into(),
                    Value::from(self.toggle_label()).try_to_owned().unwrap(),
                );
                m.insert("enabled".into(), Value::from(true).try_to_owned().unwrap());
                m.insert("visible".into(), Value::from(true).try_to_owned().unwrap());
                Some(m)
            }
            2 | 5 => {
                m.insert(
                    "type".into(),
                    Value::from("separator").try_to_owned().unwrap(),
                );
                m.insert("visible".into(), Value::from(true).try_to_owned().unwrap());
                Some(m)
            }
            3 => {
                m.insert(
                    "label".into(),
                    Value::from(i18n("Resume All")).try_to_owned().unwrap(),
                );
                m.insert(
                    "icon-name".into(),
                    Value::from("media-playback-start-symbolic")
                        .try_to_owned()
                        .unwrap(),
                );
                m.insert("enabled".into(), Value::from(true).try_to_owned().unwrap());
                m.insert("visible".into(), Value::from(true).try_to_owned().unwrap());
                Some(m)
            }
            4 => {
                m.insert(
                    "label".into(),
                    Value::from(i18n("Pause All")).try_to_owned().unwrap(),
                );
                m.insert(
                    "icon-name".into(),
                    Value::from("media-playback-pause-symbolic")
                        .try_to_owned()
                        .unwrap(),
                );
                m.insert("enabled".into(), Value::from(true).try_to_owned().unwrap());
                m.insert("visible".into(), Value::from(true).try_to_owned().unwrap());
                Some(m)
            }
            6 => {
                m.insert(
                    "label".into(),
                    Value::from(i18n("Quit")).try_to_owned().unwrap(),
                );
                m.insert(
                    "icon-name".into(),
                    Value::from("application-exit-symbolic")
                        .try_to_owned()
                        .unwrap(),
                );
                m.insert("enabled".into(), Value::from(true).try_to_owned().unwrap());
                m.insert("visible".into(), Value::from(true).try_to_owned().unwrap());
                Some(m)
            }
            _ => None,
        }
    }

    fn build_child(&self, id: i32) -> OwnedValue {
        let props = self.item_props(id).unwrap_or_default();
        Value::from((id, props, Vec::<OwnedValue>::new()))
            .try_to_owned()
            .unwrap()
    }
}

#[interface(name = "com.canonical.dbusmenu")]
impl DBusMenu {
    #[zbus(property)]
    fn version(&self) -> u32 {
        3
    }

    #[zbus(property)]
    fn text_direction(&self) -> &str {
        "ltr"
    }

    #[zbus(property)]
    fn status(&self) -> &str {
        "normal"
    }

    #[zbus(property)]
    fn icon_theme_path(&self) -> Vec<String> {
        Vec::new()
    }

    fn get_layout(
        &self,
        parent_id: i32,
        _recursion_depth: i32,
        _property_names: Vec<String>,
    ) -> (u32, (i32, HashMap<String, OwnedValue>, Vec<OwnedValue>)) {
        let rev = self.state.revision.load(Ordering::Relaxed);
        if parent_id != 0 {
            return (rev, (parent_id, HashMap::new(), Vec::new()));
        }

        let mut root_props: HashMap<String, OwnedValue> = HashMap::new();
        root_props.insert(
            "children-display".into(),
            Value::from("submenu").try_to_owned().unwrap(),
        );

        let children = vec![
            self.build_child(1),
            self.build_child(2),
            self.build_child(3),
            self.build_child(4),
            self.build_child(5),
            self.build_child(6),
        ];

        (rev, (0, root_props, children))
    }

    fn get_group_properties(
        &self,
        ids: Vec<i32>,
        _property_names: Vec<String>,
    ) -> Vec<(i32, HashMap<String, OwnedValue>)> {
        ids.into_iter()
            .filter_map(|id| self.item_props(id).map(|props| (id, props)))
            .collect()
    }

    fn get_property(&self, id: i32, name: &str) -> OwnedValue {
        self.item_props(id)
            .and_then(|mut m| m.remove(name))
            .unwrap_or_else(|| Value::from("").try_to_owned().unwrap())
    }

    fn event(&self, id: i32, event_id: &str, _data: Value<'_>, _timestamp: u32) {
        if event_id != "clicked" {
            return;
        }
        match id {
            1 => {
                let _ = self.tx.try_send(TrayAction::ToggleWindow);
            }
            3 => {
                let _ = self.tx.try_send(TrayAction::ResumeAll);
            }
            4 => {
                let _ = self.tx.try_send(TrayAction::PauseAll);
            }
            6 => {
                let _ = self.tx.try_send(TrayAction::Quit);
            }
            _ => {}
        }
    }

    fn event_group(&self, events: Vec<(i32, String, Value<'_>, u32)>) -> Vec<i32> {
        for (id, event_id, data, timestamp) in events {
            self.event(id, &event_id, data, timestamp);
        }
        Vec::new()
    }

    fn about_to_show(&self, id: i32) -> bool {
        if id == 0 {
            self.state.dirty.swap(false, Ordering::Relaxed)
        } else {
            false
        }
    }

    fn about_to_show_group(&self, ids: Vec<i32>) -> (Vec<i32>, Vec<i32>) {
        let mut updates = Vec::new();
        for id in ids {
            if self.about_to_show(id) {
                updates.push(id);
            }
        }
        (updates, Vec::new())
    }

    #[zbus(signal)]
    async fn layout_updated(
        emitter: &SignalEmitter<'_>,
        revision: u32,
        parent: i32,
    ) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn items_properties_updated(
        emitter: &SignalEmitter<'_>,
        updated_props: Vec<(i32, HashMap<String, Value<'_>>)>,
        removed_props: Vec<(i32, Vec<String>)>,
    ) -> zbus::Result<()>;

    #[zbus(signal)]
    async fn item_activation_requested(
        emitter: &SignalEmitter<'_>,
        id: i32,
        timestamp: u32,
    ) -> zbus::Result<()>;
}

const SNI_OBJECT_PATH: &str = "/StatusNotifierItem";

async fn watcher_has_owner(conn: &Connection) -> bool {
    match conn
        .call_method(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            Some("org.freedesktop.DBus"),
            "NameHasOwner",
            &("org.kde.StatusNotifierWatcher",),
        )
        .await
    {
        Ok(reply) => reply.body().deserialize::<bool>().unwrap_or(false),
        Err(_) => false,
    }
}

async fn ensure_sni_exported_and_registered(
    conn: &Connection,
    pending_sni: &Arc<Mutex<Option<StatusNotifierItem>>>,
) {
    // Only export /StatusNotifierItem once StatusNotifierWatcher is present on the bus,
    // and register by object path ("/StatusNotifierItem") without claiming a separate
    // org.kde.StatusNotifierItem-<pid>-1 well-known name. This avoids a GNOME
    // appindicatorsupport startup/reload race where _seekStatusNotifierItems() registers
    // the unique bus name separately from the well-known name and creates duplicate icons.
    let to_export = pending_sni.lock().ok().and_then(|mut slot| slot.take());
    if let Some(sni) = to_export {
        if let Err(e) = conn.object_server().at(SNI_OBJECT_PATH, sni).await {
            warn!("Could not export StatusNotifierItem object: {e}");
            return;
        }
    }

    match conn
        .call_method(
            Some("org.kde.StatusNotifierWatcher"),
            "/StatusNotifierWatcher",
            Some("org.kde.StatusNotifierWatcher"),
            "RegisterStatusNotifierItem",
            &(SNI_OBJECT_PATH,),
        )
        .await
    {
        Ok(_) => debug!("Registered StatusNotifierItem tray icon ({SNI_OBJECT_PATH})"),
        Err(e) => debug!("StatusNotifierWatcher not available: {e}"),
    }
}

pub struct TrayHandle {
    conn: Option<Connection>,
    tooltip: Arc<Mutex<TrayTooltipState>>,
    menu_state: Arc<DBusMenuState>,
    watcher_stop: Option<async_channel::Sender<()>>,
}

impl Drop for TrayHandle {
    fn drop(&mut self) {
        if let Some(stop) = self.watcher_stop.take() {
            let _ = stop.try_send(());
        }
    }
}

impl TrayHandle {
    pub async fn start(tx: Sender<TrayAction>, initial_window_visible: bool) -> Self {
        let tooltip = Arc::new(Mutex::new(TrayTooltipState {
            description: i18n("Running in background"),
        }));
        let menu_state = Arc::new(DBusMenuState {
            window_visible: AtomicBool::new(initial_window_visible),
            revision: AtomicU32::new(1),
            dirty: AtomicBool::new(false),
        });

        let pending_sni = Arc::new(Mutex::new(Some(StatusNotifierItem {
            tx: tx.clone(),
            pixmap: build_tray_icon_pixmaps(),
            tooltip: tooltip.clone(),
        })));
        let menu = DBusMenu {
            tx,
            state: menu_state.clone(),
        };

        let conn_res = zbus::connection::Builder::session()
            .and_then(|b| b.serve_at("/MenuBar", menu));

        let conn = match conn_res {
            Ok(builder) => match builder.build().await {
                Ok(c) => Some(c),
                Err(e) => {
                    warn!("Could not connect to session D-Bus for tray icon: {e}");
                    None
                }
            },
            Err(e) => {
                warn!("Could not build tray D-Bus service: {e}");
                None
            }
        };

        let mut watcher_stop = None;
        if let Some(ref c) = conn {
            // Subscribe to NameOwnerChanged before checking watcher presence so a watcher
            // appearing concurrently during desktop startup is never missed.
            let (stop_tx, stop_rx) = async_channel::bounded::<()>(1);
            watcher_stop = Some(stop_tx);
            let conn_watch = c.clone();
            let sni_watch = pending_sni.clone();
            let stream_opt = match DBusProxy::new(&conn_watch).await {
                Ok(dbus_proxy) => dbus_proxy.receive_name_owner_changed().await.ok(),
                Err(_) => None,
            };

            if watcher_has_owner(c).await {
                ensure_sni_exported_and_registered(c, &pending_sni).await;
            }

            if let Some(mut stream) = stream_opt {
                gtk::glib::MainContext::default().spawn_local(async move {
                    loop {
                        let next_sig = stream.next();
                        let stop_fut = stop_rx.recv();
                        match futures::future::select(
                            std::pin::pin!(next_sig),
                            std::pin::pin!(stop_fut),
                        )
                        .await
                        {
                            futures::future::Either::Left((Some(signal), _)) => {
                                if let Ok(args) = signal.args() {
                                    if args.name() == "org.kde.StatusNotifierWatcher"
                                        && args.new_owner().is_some()
                                    {
                                        ensure_sni_exported_and_registered(&conn_watch, &sni_watch)
                                            .await;
                                    }
                                }
                            }
                            _ => break,
                        }
                    }
                });
            }
        }

        Self {
            conn,
            tooltip,
            menu_state,
            watcher_stop,
        }
    }

    pub fn update_tooltip(&self, description: String) {
        let changed = if let Ok(mut guard) = self.tooltip.lock() {
            if guard.description == description {
                false
            } else {
                guard.description = description;
                true
            }
        } else {
            false
        };
        if changed {
            if let Some(conn) = self.conn.clone() {
                gtk::glib::MainContext::default().spawn_local(async move {
                    if let Ok(iface) = conn
                        .object_server()
                        .interface::<_, StatusNotifierItem>("/StatusNotifierItem")
                        .await
                    {
                        let _ = StatusNotifierItem::new_tool_tip(iface.signal_emitter()).await;
                    }
                });
            }
        }
    }

    pub fn set_window_visible(&self, visible: bool) {
        let prev = self
            .menu_state
            .window_visible
            .swap(visible, Ordering::Relaxed);
        if prev == visible {
            return;
        }
        let rev = self.menu_state.revision.fetch_add(1, Ordering::Relaxed) + 1;
        self.menu_state.dirty.store(true, Ordering::Relaxed);

        if let Some(conn) = self.conn.clone() {
            let label = if visible {
                i18n("Hide Torrent Client")
            } else {
                i18n("Show Torrent Client")
            };
            gtk::glib::MainContext::default().spawn_local(async move {
                if let Ok(iface) = conn
                    .object_server()
                    .interface::<_, DBusMenu>("/MenuBar")
                    .await
                {
                    let emitter = iface.signal_emitter();
                    let mut props: HashMap<String, Value<'_>> = HashMap::new();
                    props.insert("label".into(), Value::from(label.as_str()));
                    let _ = DBusMenu::items_properties_updated(emitter, vec![(1, props)], vec![])
                        .await;
                    let _ = DBusMenu::layout_updated(emitter, rev, 0).await;
                }
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fallback_pixmap_produces_valid_argb32_buffer() {
        let (w, h, data) = build_fallback_pixmap(22);
        assert_eq!((w, h), (22, 22));
        assert_eq!(data.len(), 22 * 22 * 4);
        // Center pixel should be opaque (arrow shaft) and corner pixel transparent
        let center_idx = ((11 * 22 + 11) * 4) as usize;
        assert_eq!(data[center_idx], 255);
        assert_eq!(data[0], 0);
    }
}
