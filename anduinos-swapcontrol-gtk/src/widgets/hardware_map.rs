//! Live Hardware Memory Map — Pure GTK4/Cairo vector hardware cutaway widget.
//!
//! Renders an auto-detected hardware cutaway (Laptop D-side, Desktop open tower,
//! SoC unified LPDDR, or Virtual Machine topology) using the canonical Glass Card
//! v1.3 Focus + GNOME OKLCH equal-luminance palette:
//! - GNOME Blue   (#3584e4): Active Apps
//! - GNOME Purple (#9141ac): ZRAM Compressed in RAM
//! - GNOME Green  (#3a944a): Buffers & Cache (reclaimable)
//! - GNOME Amber  (#c88800): Disk Swap (top bar on drives)
//! - GNOME Slate  (#6f8396): Disk Filesystem Space (bottom bar on drives)
//!
//! Uses native GTK4 HeightForWidth sizing so the cutaway cleanly fills the full
//! glass card width from 720p up to 4K with crisp, legible typography, gentle
//! low-CPU animations (auto-paused when hidden/unfocused), and hover tooltips.

use adw::subclass::prelude::*;
use gtk::glib;
use gtk::prelude::*;
use std::cell::RefCell;
use std::f64::consts::PI;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::hardware_topology::{
    ChassisKind, DimmSlotVisual, DriveMedia, DriveTopology, HardwareTopology,
};
use crate::swap::ram_info::{
    format_compact_bytes, format_compact_pair, format_usage_pair, MemoryBreakdown,
};

const VIEW_W: f64 = 900.0;
const VIEW_H: f64 = 380.0;

#[derive(Debug, Clone)]
struct HitZone {
    id: String,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    tooltip: String,
}

#[derive(Debug, Clone)]
struct MapState {
    breakdown: MemoryBreakdown,
    topology: Option<HardwareTopology>,
    phase: f64,
    hovered_id: Option<String>,
    zones: Vec<HitZone>,
}

impl Default for MapState {
    fn default() -> Self {
        Self {
            breakdown: MemoryBreakdown::default(),
            topology: None,
            phase: 0.28,
            hovered_id: None,
            zones: Vec::new(),
        }
    }
}

#[derive(Clone, Copy)]
struct Palette {
    chassis_outer: (f64, f64, f64),
    chassis_inner: (f64, f64, f64),
    chassis_stroke: (f64, f64, f64, f64),
    pcb_bg: (f64, f64, f64),
    pcb_stroke: (f64, f64, f64, f64),
    module_bg: (f64, f64, f64),
    module_stroke: (f64, f64, f64, f64),
    slot_empty: (f64, f64, f64),
    slot_stroke: (f64, f64, f64, f64),
    metal_hi: (f64, f64, f64),
    metal_lo: (f64, f64, f64),
    copper_hi: (f64, f64, f64),
    copper_lo: (f64, f64, f64),
    gold: (f64, f64, f64),
    text_hi: (f64, f64, f64),
    text_mid: (f64, f64, f64),
    text_dim: (f64, f64, f64),
    c_app: (f64, f64, f64),
    c_zram: (f64, f64, f64),
    c_zram_fg: (f64, f64, f64),
    c_cache: (f64, f64, f64),
    c_free: (f64, f64, f64, f64),
    c_swap: (f64, f64, f64),
    c_swap_fg: (f64, f64, f64),
    c_disk: (f64, f64, f64),
    c_disk_fg: (f64, f64, f64),
    c_bat: (f64, f64, f64),
    trace_idle: (f64, f64, f64, f64),
}

fn palette(dark: bool) -> Palette {
    if dark {
        Palette {
            chassis_outer: (0.114, 0.153, 0.220),
            chassis_inner: (0.075, 0.106, 0.157),
            chassis_stroke: (1.0, 1.0, 1.0, 0.13),
            pcb_bg: (0.063, 0.094, 0.141),
            pcb_stroke: (0.55, 0.71, 0.88, 0.13),
            module_bg: (0.102, 0.137, 0.200),
            module_stroke: (1.0, 1.0, 1.0, 0.16),
            slot_empty: (0.055, 0.082, 0.125),
            slot_stroke: (1.0, 1.0, 1.0, 0.10),
            metal_hi: (0.204, 0.255, 0.337),
            metal_lo: (0.125, 0.161, 0.220),
            copper_hi: (0.541, 0.365, 0.259),
            copper_lo: (0.373, 0.243, 0.165),
            gold: (0.784, 0.639, 0.353),
            text_hi: (0.945, 0.961, 0.984),
            text_mid: (0.640, 0.702, 0.796),
            text_dim: (0.455, 0.525, 0.620),
            c_app: glass::COLOR_APP_DARK,
            c_zram: glass::COLOR_ZRAM_DARK,
            c_zram_fg: (0.753, 0.518, 0.847),
            c_cache: glass::COLOR_CACHE_DARK,
            c_free: (1.0, 1.0, 1.0, 0.08),
            c_swap: glass::COLOR_SWAP_DARK,
            c_swap_fg: (0.945, 0.710, 0.110),
            c_disk: glass::COLOR_DISK_DARK,
            c_disk_fg: (0.706, 0.769, 0.839),
            c_bat: (0.086, 0.125, 0.180),
            trace_idle: (1.0, 1.0, 1.0, 0.09),
        }
    } else {
        Palette {
            chassis_outer: (0.886, 0.910, 0.949),
            chassis_inner: (0.933, 0.953, 0.976),
            chassis_stroke: (0.059, 0.090, 0.165, 0.16),
            pcb_bg: (0.906, 0.933, 0.965),
            pcb_stroke: (0.118, 0.255, 0.412, 0.14),
            module_bg: (0.957, 0.973, 0.992),
            module_stroke: (0.059, 0.090, 0.165, 0.18),
            slot_empty: (0.867, 0.894, 0.937),
            slot_stroke: (0.059, 0.090, 0.165, 0.13),
            metal_hi: (0.769, 0.812, 0.875),
            metal_lo: (0.655, 0.710, 0.788),
            copper_hi: (0.698, 0.486, 0.353),
            copper_lo: (0.549, 0.357, 0.235),
            gold: (0.722, 0.565, 0.220),
            text_hi: (0.086, 0.125, 0.188),
            text_mid: (0.270, 0.329, 0.420),
            text_dim: (0.400, 0.467, 0.560),
            c_app: glass::COLOR_APP_LIGHT,
            c_zram: glass::COLOR_ZRAM_LIGHT,
            c_zram_fg: (0.478, 0.192, 0.576),
            c_cache: glass::COLOR_CACHE_LIGHT,
            c_free: (0.059, 0.090, 0.165, 0.09),
            c_swap: glass::COLOR_SWAP_LIGHT,
            c_swap_fg: (0.651, 0.431, 0.0),
            c_disk: glass::COLOR_DISK_LIGHT,
            c_disk_fg: (0.260, 0.335, 0.415),
            c_bat: (0.894, 0.918, 0.957),
            trace_idle: (0.059, 0.090, 0.165, 0.11),
        }
    }
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct HardwareMap {
        pub(super) state: RefCell<MapState>,
        pub anim_timer: RefCell<Option<glib::SourceId>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for HardwareMap {
        const NAME: &'static str = "SwapHardwareMap";
        type Type = super::HardwareMap;
        type ParentType = gtk::DrawingArea;
    }

    impl ObjectImpl for HardwareMap {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup();
        }

        fn dispose(&self) {
            self.obj().stop_animation();
        }
    }

    impl WidgetImpl for HardwareMap {
        fn request_mode(&self) -> gtk::SizeRequestMode {
            gtk::SizeRequestMode::HeightForWidth
        }

        fn measure(&self, orientation: gtk::Orientation, for_size: i32) -> (i32, i32, i32, i32) {
            match orientation {
                gtk::Orientation::Horizontal => (540, 1020, -1, -1),
                gtk::Orientation::Vertical => {
                    let target = if for_size > 0 {
                        ((for_size as f64) * (VIEW_H / VIEW_W))
                            .round()
                            .clamp(290.0, 480.0) as i32
                    } else {
                        380
                    };
                    (target, target, -1, -1)
                }
                _ => (0, 0, -1, -1),
            }
        }
    }

    impl DrawingAreaImpl for HardwareMap {}
}

glib::wrapper! {
    pub struct HardwareMap(ObjectSubclass<imp::HardwareMap>)
        @extends gtk::Widget, gtk::DrawingArea,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl HardwareMap {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    fn setup(&self) {
        self.set_hexpand(true);
        self.set_has_tooltip(true);

        // Draw callback
        let weak = self.downgrade();
        self.set_draw_func(move |area, cr, width, height| {
            let Some(map) = weak.upgrade() else { return };
            let dark = adw::StyleManager::default().is_dark();
            let mut st = map.imp().state.borrow_mut();
            let zones = draw_hardware_map(area, cr, width as f64, height as f64, dark, &st);
            st.zones = zones;
        });

        // Pointer motion -> hover border highlight
        let motion = gtk::EventControllerMotion::new();
        let weak_m = self.downgrade();
        motion.connect_motion(move |_, x, y| {
            let Some(map) = weak_m.upgrade() else { return };
            let (lx, ly) = widget_to_logical(&map, x, y);
            let mut st = map.imp().state.borrow_mut();
            let hit = st
                .zones
                .iter()
                .rev()
                .find(|z| lx >= z.x && lx <= z.x + z.w && ly >= z.y && ly <= z.y + z.h)
                .map(|z| z.id.clone());
            if hit != st.hovered_id {
                st.hovered_id = hit;
                drop(st);
                map.queue_draw();
            }
        });
        let weak_l = self.downgrade();
        motion.connect_leave(move |_| {
            let Some(map) = weak_l.upgrade() else { return };
            let mut st = map.imp().state.borrow_mut();
            if st.hovered_id.is_some() {
                st.hovered_id = None;
                drop(st);
                map.queue_draw();
            }
        });
        self.add_controller(motion);

        // Native GTK tooltip with full specs for hovered hardware module
        let weak_t = self.downgrade();
        self.connect_query_tooltip(move |area, x, y, _kb, tooltip| {
            let Some(map) = weak_t.upgrade() else {
                return false;
            };
            let (lx, ly) = widget_to_logical(area, x as f64, y as f64);
            let st = map.imp().state.borrow();
            if let Some(z) = st
                .zones
                .iter()
                .rev()
                .find(|z| lx >= z.x && lx <= z.x + z.w && ly >= z.y && ly <= z.y + z.h)
            {
                tooltip.set_text(Some(&z.tooltip));
                return true;
            }
            false
        });

        // Re-draw on Dark/Light switch
        let weak_d = self.downgrade();
        adw::StyleManager::default().connect_dark_notify(move |_| {
            if let Some(map) = weak_d.upgrade() {
                map.queue_draw();
            }
        });

        // Gentle ~22 FPS animation, automatically paused when hidden/unfocused
        if std::env::var_os("ANDUINOS_STATIC_ANIM").is_none() {
            self.start_animation();
        }
    }

    fn start_animation(&self) {
        let weak = self.downgrade();
        let id = glib::timeout_add_local(std::time::Duration::from_millis(45), move || {
            let Some(map) = weak.upgrade() else {
                return glib::ControlFlow::Break;
            };
            if !map.is_mapped() || !map.is_visible() {
                return glib::ControlFlow::Continue;
            }
            let active_win = map
                .root()
                .and_then(|r| r.downcast::<gtk::Window>().ok())
                .map(|w| w.is_active())
                .unwrap_or(true);
            if !active_win {
                return glib::ControlFlow::Continue;
            }
            {
                let mut st = map.imp().state.borrow_mut();
                st.phase = (st.phase + 0.014) % 1.0;
            }
            map.queue_draw();
            glib::ControlFlow::Continue
        });
        *self.imp().anim_timer.borrow_mut() = Some(id);
    }

    fn stop_animation(&self) {
        if let Some(id) = self.imp().anim_timer.borrow_mut().take() {
            id.remove();
        }
    }

    pub fn update(&self, breakdown: MemoryBreakdown, topology: HardwareTopology) {
        {
            let mut st = self.imp().state.borrow_mut();
            st.breakdown = breakdown;
            st.topology = Some(topology);
        }
        self.queue_draw();
    }
}

impl Default for HardwareMap {
    fn default() -> Self {
        Self::new()
    }
}

fn widget_to_logical(area: &impl WidgetExt, x: f64, y: f64) -> (f64, f64) {
    let w = area.width() as f64;
    let h = area.height() as f64;
    if w <= 1.0 || h <= 1.0 {
        return (0.0, 0.0);
    }
    let scale = (w / VIEW_W).min(h / VIEW_H);
    let ox = (w - VIEW_W * scale) / 2.0;
    let oy = (h - VIEW_H * scale) / 2.0;
    ((x - ox) / scale, (y - oy) / scale)
}

fn draw_hardware_map(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    w: f64,
    h: f64,
    dark: bool,
    state: &MapState,
) -> Vec<HitZone> {
    let mut zones = Vec::new();
    let Some(topo) = state.topology.as_ref() else {
        return zones;
    };
    let p = palette(dark);
    let scale = (w / VIEW_W).min(h / VIEW_H).max(0.1);
    let ox = (w - VIEW_W * scale) / 2.0;
    let oy = (h - VIEW_H * scale) / 2.0;

    cr.save().ok();
    cr.translate(ox, oy);
    cr.scale(scale, scale);

    let bd = state.breakdown;
    let ram_segs = compute_ram_segments(&bd, &p);

    match topo.chassis {
        ChassisKind::Laptop => draw_laptop(area, cr, &p, topo, &bd, &ram_segs, state, &mut zones),
        ChassisKind::Desktop => draw_desktop(area, cr, &p, topo, &bd, &ram_segs, state, &mut zones),
        ChassisKind::SoC => draw_soc(area, cr, &p, topo, &bd, &ram_segs, state, &mut zones),
        ChassisKind::VirtualMachine => {
            draw_vm(area, cr, &p, topo, &bd, &ram_segs, state, &mut zones)
        }
    }

    cr.restore().ok();
    zones
}

fn compute_ram_segments(bd: &MemoryBreakdown, p: &Palette) -> Vec<(f64, (f64, f64, f64))> {
    if bd.total == 0 {
        return Vec::new();
    }
    let tot = bd.total as f64;
    vec![
        (bd.apps_active as f64 / tot, p.c_app),
        (bd.zram_in_ram as f64 / tot, p.c_zram),
        ((bd.buffers + bd.cached) as f64 / tot, p.c_cache),
    ]
}

// ─── Chassis 1: Laptop D-Side Cutaway ────────────────────────────────────────

#[allow(clippy::too_many_arguments)]
fn draw_laptop(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    p: &Palette,
    topo: &HardwareTopology,
    bd: &MemoryBreakdown,
    ram_segs: &[(f64, (f64, f64, f64))],
    state: &MapState,
    zones: &mut Vec<HitZone>,
) {
    let (cx, cy, cw, ch) = (4.0, 4.0, 892.0, 372.0);

    // Outer & inner aluminum unibody shell
    rounded_rect(cr, cx, cy, cw, ch, 26.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.6);
    let _ = cr.stroke();

    rounded_rect(cr, cx + 12.0, cy + 12.0, cw - 24.0, ch - 24.0, 19.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Rubber feet & screws
    for &(fx, fy) in &[
        (cx + 38.0, cy + 4.0),
        (cx + cw - 102.0, cy + 4.0),
        (cx + 38.0, cy + ch - 8.5),
        (cx + cw - 102.0, cy + ch - 8.5),
    ] {
        rounded_rect(cr, fx, fy, 64.0, 4.5, 2.2);
        set_rgb(cr, p.metal_lo);
        let _ = cr.fill();
    }
    for &(sx, sy) in &[
        (cx + 25.0, cy + 25.0),
        (cx + cw - 25.0, cy + 25.0),
        (cx + 25.0, cy + ch - 25.0),
        (cx + cw - 25.0, cy + ch - 25.0),
    ] {
        draw_screw(cr, sx, sy, 3.0, p);
    }

    // Main motherboard PCB (top half)
    rounded_rect(cr, cx + 26.0, cy + 24.0, cw - 52.0, 166.0, 12.0);
    set_rgb(cr, p.pcb_bg);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.pcb_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Bus traces: CPU <-> RAM and CPU -> NVMe
    let has_zram = bd.zram_disk_size > 0;
    let primary_drive = topo.drives.first();
    let has_disk_swap = primary_drive.is_some_and(|d| d.has_swap());

    let ram_trace = &[(382.0, 134.0), (382.0, 174.0), (478.0, 174.0), (478.0, 214.0)];
    draw_polyline(cr, ram_trace, (p.c_app.0, p.c_app.1, p.c_app.2, 0.34), 2.2, false);
    draw_pulse_on_path(cr, ram_trace, state.phase, p.c_app, 3.4);

    let zram_trace = &[(398.0, 134.0), (398.0, 162.0), (508.0, 162.0), (508.0, 214.0)];
    let zram_trace_col = if has_zram {
        (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.38)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, zram_trace, zram_trace_col, 2.2, false);
    if has_zram {
        draw_pulse_on_path(cr, zram_trace, (state.phase + 0.45) % 1.0, p.c_zram, 3.2);
    }

    let swap_trace = &[(546.0, 102.0), (664.0, 102.0), (664.0, 184.0), (748.0, 184.0), (748.0, 216.0)];
    let swap_trace_col = if has_disk_swap {
        (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.40)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, swap_trace, swap_trace_col, 2.0, true);
    if has_disk_swap {
        draw_pulse_on_path(cr, swap_trace, (state.phase + 0.72) % 1.0, p.c_swap, 3.1);
    }

    // Dual copper heatpipes
    draw_heatpipe(cr, 146.0, 92.0, 754.0, 11.0, 0.80, p);
    draw_heatpipe(cr, 146.0, 107.0, 754.0, 7.0, 0.62, p);

    // Twin cooling fans
    let fan_angle = state.phase * 2.0 * PI;
    let fan0 = topo.fan_rpms.first().copied();
    let fan1 = topo.fan_rpms.get(1).copied().or(fan0);
    draw_fan(cr, 128.0, 100.0, 48.0, if fan0.is_some() { fan_angle } else { 0.0 }, p);
    if let Some(rpm) = fan0 {
        draw_text(area, cr, 128.0, 168.0, &format!("{rpm} RPM"), 11.0, true, true, p.text_mid, 0.5);
        zones.push(HitZone {
            id: "fan0".to_string(),
            x: 78.0,
            y: 50.0,
            w: 100.0,
            h: 122.0,
            tooltip: format!("{}: {} RPM", i18n("Cooling Fan"), rpm),
        });
    }
    draw_fan(cr, 772.0, 100.0, 48.0, if fan1.is_some() { -fan_angle } else { 0.0 }, p);
    if let Some(rpm) = fan1 {
        draw_text(area, cr, 772.0, 168.0, &format!("{rpm} RPM"), 11.0, true, true, p.text_mid, 0.5);
        zones.push(HitZone {
            id: "fan1".to_string(),
            x: 722.0,
            y: 50.0,
            w: 100.0,
            h: 122.0,
            tooltip: format!("{}: {} RPM", i18n("Cooling Fan"), rpm),
        });
    }

    // CPU die
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    draw_cpu_block(area, cr, 326.0, 62.0, 106.0, 74.0, "CPU", cpu_hovered, p);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 326.0,
        y: 62.0,
        w: 106.0,
        h: 74.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // ZRAM compression chip
    let zram_hovered = state.hovered_id.as_deref() == Some("zram");
    rounded_rect(cr, 452.0, 68.0, 94.0, 62.0, 9.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if has_zram || zram_hovered {
        set_rgb(cr, p.c_zram);
        cr.set_line_width(if zram_hovered { 1.8 } else { 1.3 });
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.1);
    }
    let _ = cr.stroke();
    draw_text(area, cr, 499.0, 93.0, "ZRAM", 10.5, true, true, p.text_mid, 0.5);
    let zram_badge = if let Some(ratio) = bd.compression_ratio {
        format!("{:.1}×", ratio)
    } else if has_zram {
        i18n("Idle")
    } else {
        i18n("Off")
    };
    draw_text(
        area,
        cr,
        499.0,
        115.0,
        &zram_badge,
        13.5,
        true,
        true,
        if has_zram { p.c_zram_fg } else { p.text_dim },
        0.5,
    );
    zones.push(HitZone {
        id: "zram".to_string(),
        x: 452.0,
        y: 68.0,
        w: 94.0,
        h: 62.0,
        tooltip: build_zram_tooltip(bd),
    });

    // Battery pack (bottom-left)
    let (bx, by, bw, bh) = (30.0, 212.0, 298.0, 134.0);
    let bat_hovered = state.hovered_id.as_deref() == Some("battery");
    rounded_rect(cr, bx, by, bw, bh, 12.0);
    set_rgb(cr, p.c_bat);
    let _ = cr.fill_preserve();
    if bat_hovered {
        set_rgb(cr, p.c_cache);
        cr.set_line_width(1.4);
    } else {
        set_rgba(cr, p.slot_stroke);
        cr.set_line_width(1.1);
    }
    let _ = cr.stroke();

    if let Some(bat) = topo.battery.as_ref() {
        let fill_w = (bw - 4.0) * (bat.percent as f64 / 100.0);
        rounded_rect(cr, bx + 2.0, by + 2.0, fill_w.max(8.0), bh - 4.0, 10.0);
        cr.set_source_rgba(p.c_cache.0, p.c_cache.1, p.c_cache.2, 0.11);
        let _ = cr.fill();
        draw_text(
            area,
            cr,
            bx + bw / 2.0,
            by + bh / 2.0 + 7.0,
            &format!("{}%", bat.percent),
            19.0,
            true,
            true,
            p.text_mid,
            0.5,
        );
        zones.push(HitZone {
            id: "battery".to_string(),
            x: bx,
            y: by,
            w: bw,
            h: bh,
            tooltip: build_battery_tooltip(bat),
        });
    }
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    cr.move_to(bx + bw / 3.0, by + 14.0);
    cr.line_to(bx + bw / 3.0, by + bh - 14.0);
    cr.move_to(bx + bw * 2.0 / 3.0, by + 14.0);
    cr.line_to(bx + bw * 2.0 / 3.0, by + bh - 14.0);
    let _ = cr.stroke();

    // Dual Horizontal SO-DIMM sticks (bottom-middle, preserving real empty/populated slots)
    let populated_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_slot_total = bd.total / populated_count as u64;
    let total_populated_bytes = populated_capacity_bytes(&topo.slots, per_slot_total);
    for (idx, slot) in topo.slots.iter().take(2).enumerate() {
        let sy = 214.0 + idx as f64 * 69.0;
        let id = format!("ram-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        if !slot.populated {
            rounded_rect(cr, 348.0, sy, 250.0, 61.0, 7.0);
            set_rgb(cr, p.slot_empty);
            let _ = cr.fill_preserve();
            set_rgba(cr, p.slot_stroke);
            cr.set_dash(&[4.0, 3.0], 0.0);
            cr.set_line_width(1.1);
            let _ = cr.stroke();
            cr.set_dash(&[], 0.0);
            draw_text(area, cr, 473.0, sy + 35.0, &slot.locator, 10.5, false, true, p.text_dim, 0.5);
            continue;
        }
        let slot_total_bytes = slot_capacity_bytes(slot, per_slot_total);
        let slot_used_bytes = allocate_slot_used_bytes(
            slot_total_bytes,
            total_populated_bytes,
            bd.used,
            populated_count,
        );
        let cap_label = format_compact_pair(slot_used_bytes, slot_total_bytes);
        draw_sodimm_h(area, cr, 348.0, sy, 250.0, 61.0, &cap_label, ram_segs, hovered, p);
        zones.push(HitZone {
            id,
            x: 348.0,
            y: sy,
            w: 250.0,
            h: 61.0,
            tooltip: build_dimm_tooltip(slot, slot_used_bytes, slot_total_bytes, bd, topo.dmidecode_unlocked),
        });
    }

    // Primary M.2 NVMe / Drive (bottom-right, generous 250x120 dual-bar card)
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 620.0, 218.0, 248.0, 120.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 620.0,
            y: 218.0,
            w: 248.0,
            h: 120.0,
            tooltip: build_drive_tooltip(drive),
        });
    }
}

// ─── Chassis 2: Desktop Mid-Tower Open Side-Panel (Clean, Bold, Readable) ───

#[allow(clippy::too_many_arguments)]
fn draw_desktop(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    p: &Palette,
    topo: &HardwareTopology,
    bd: &MemoryBreakdown,
    ram_segs: &[(f64, (f64, f64, f64))],
    state: &MapState,
    zones: &mut Vec<HitZone>,
) {
    let (cx, cy, cw, ch) = (4.0, 4.0, 892.0, 372.0);

    rounded_rect(cr, cx, cy, cw, ch, 18.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.6);
    let _ = cr.stroke();

    rounded_rect(cr, cx + 12.0, cy + 12.0, cw - 24.0, ch - 24.0, 13.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Primary M.2 NVMe / RAID / SATA on motherboard, up to 2 secondary drives on right.
    // On single-drive desktops/mini-PCs with <=4 DIMM slots, center the 512px motherboard;
    // on >4-slot servers/workstations with no side bays, expand the motherboard across the
    // full chassis so up to 24 physical DIMM slots render clearly with bank separation.
    let mb_drive = topo.drives.first();
    let side_drives: Vec<&DriveTopology> = topo.drives.iter().skip(1).take(2).collect();
    let (visible_slots, hidden_populated) = select_desktop_display_slots(&topo.slots);
    let slot_count = visible_slots.len().max(1);
    let wide_server_mb = side_drives.is_empty() && slot_count > 4;
    let dx = if side_drives.is_empty() && !wide_server_mb { 166.0 } else { 0.0 };

    // Full-height ATX / Server Motherboard (zero wasted Rear I/O or PSU bar clutter)
    let (mb_x, mb_y, mb_w, mb_h) = if wide_server_mb {
        (28.0, 28.0, 840.0, 324.0)
    } else {
        (28.0 + dx, 28.0, 512.0, 324.0)
    };
    rounded_rect(cr, mb_x, mb_y, mb_w, mb_h, 12.0);
    set_rgb(cr, p.pcb_bg);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.pcb_stroke);
    cr.set_line_width(1.1);
    let _ = cr.stroke();

    for &(sx, sy) in &[
        (mb_x + 11.0, mb_y + 11.0),
        (mb_x + mb_w - 11.0, mb_y + 11.0),
        (mb_x + 11.0, mb_y + mb_h - 11.0),
        (mb_x + mb_w - 11.0, mb_y + mb_h - 11.0),
    ] {
        draw_screw(cr, sx, sy, 2.5, p);
    }

    let (dimm_w, pitch, bay_start_x, bank_gap) = if slot_count <= 4 {
        let dimm_w = 44.0;
        let pitch = 61.0;
        let bay_total_w = (slot_count as f64 - 1.0) * pitch + dimm_w;
        let bay_start_x = 284.0 + dx + ((3.0 * pitch + dimm_w) - bay_total_w) / 2.0;
        (dimm_w, pitch, bay_start_x, 0.0)
    } else {
        let bay_origin = if wide_server_mb { 292.0 } else { 280.0 + dx };
        let bay_span = if wide_server_mb { 556.0 } else { 246.0 };
        let bank_gap = if slot_count >= 8 && slot_count % 2 == 0 {
            if wide_server_mb { 16.0 } else { 6.0 }
        } else {
            0.0
        };
        let avail = bay_span - bank_gap;
        let max_pitch = if wide_server_mb { 56.0 } else { 46.0 };
        let pitch = (avail / slot_count as f64).min(max_pitch);
        let gap = (pitch * 0.28).clamp(2.5, 11.0);
        let dimm_w = (pitch - gap).clamp(6.5, 42.0);
        let bay_total_w = (slot_count as f64 - 1.0) * pitch + dimm_w + bank_gap;
        let bay_start_x = bay_origin + (bay_span - bay_total_w) / 2.0;
        (dimm_w, pitch, bay_start_x, bank_gap)
    };

    let has_zram = bd.zram_disk_size > 0;
    let mb_has_swap = mb_drive.is_some_and(|d| d.has_swap());

    // Traces: CPU <-> DIMMs and CPU -> NVMe
    let t_ram = &[(184.0 + dx, 96.0), (bay_start_x, 96.0)];
    draw_polyline(cr, t_ram, (p.c_app.0, p.c_app.1, p.c_app.2, 0.34), 2.2, false);
    draw_pulse_on_path(cr, t_ram, state.phase, p.c_app, 3.4);

    let t_zram = &[(184.0 + dx, 118.0), (bay_start_x, 118.0)];
    let zc = if has_zram {
        (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.38)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, t_zram, zc, 2.2, false);
    if has_zram {
        draw_pulse_on_path(cr, t_zram, (state.phase + 0.5) % 1.0, p.c_zram, 3.2);
    }

    let t_swap = &[(120.0 + dx, 168.0), (120.0 + dx, 212.0)];
    let sc = if mb_has_swap {
        (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.40)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, t_swap, sc, 2.2, true);
    if mb_has_swap {
        draw_pulse_on_path(cr, t_swap, (state.phase + 0.3) % 1.0, p.c_swap, 3.2);
    }

    // Side storage bay traces
    for (i, d) in side_drives.iter().enumerate() {
        let ty = if i == 0 { 104.0 } else { 274.0 };
        let path = &[
            (540.0, 180.0 + i as f64 * 12.0),
            (552.0, 180.0 + i as f64 * 12.0),
            (552.0, ty),
            (566.0, ty),
        ];
        let col = if d.has_swap() {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.40)
        } else {
            p.trace_idle
        };
        draw_polyline(cr, path, col, 1.8, d.has_swap());
        if d.has_swap() {
            draw_pulse_on_path(cr, path, (state.phase + 0.65) % 1.0, p.c_swap, 3.0);
        }
    }

    // CPU Cooler Block
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    rounded_rect(cr, 56.0 + dx, 48.0, 128.0, 120.0, 16.0);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill_preserve();
    set_rgba(
        cr,
        if cpu_hovered {
            (p.c_app.0, p.c_app.1, p.c_app.2, 0.92)
        } else {
            p.chassis_stroke
        },
    );
    cr.set_line_width(1.5);
    let _ = cr.stroke();
    cr.arc(120.0 + dx, 108.0, 36.0, 0.0, 2.0 * PI);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgb(cr, p.c_app);
    cr.set_line_width(1.6);
    let _ = cr.stroke();
    draw_text(area, cr, 120.0 + dx, 113.0, "CPU", 14.0, true, true, p.text_hi, 0.5);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 56.0 + dx,
        y: 48.0,
        w: 128.0,
        h: 120.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // Vertical DIMM slots: exact SMBIOS physical order up to 24 slots (with bank split on
    // dual-socket 8/12/16/24-slot server boards).
    let total_pop_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_slot_total = bd.total / total_pop_count as u64;
    let total_populated_bytes = populated_capacity_bytes(&topo.slots, per_slot_total);
    let half_bank = slot_count / 2;
    for (idx, slot) in visible_slots.iter().enumerate() {
        let extra_gap = if bank_gap > 0.0 && idx >= half_bank { bank_gap } else { 0.0 };
        let slot_x = bay_start_x + idx as f64 * pitch + extra_gap;
        let id = format!("dimm-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let slot_total_bytes = slot_capacity_bytes(slot, per_slot_total);
        let slot_used_bytes = allocate_slot_used_bytes(
            slot_total_bytes,
            total_populated_bytes,
            bd.used,
            total_pop_count,
        );
        let cap = if !slot.populated {
            String::new()
        } else if pitch >= 54.0 {
            format_compact_pair(slot_used_bytes, slot_total_bytes).replace(" / ", "/")
        } else if pitch >= 28.0 {
            if slot.size_gb > 0 {
                format!("{}G", slot.size_gb)
            } else {
                format_compact_bytes(slot_total_bytes)
            }
        } else {
            String::new()
        };
        let label_size = if pitch >= 54.0 {
            if slot_count >= 4 { 9.8 } else { 11.5 }
        } else {
            8.8
        };
        draw_dimm_v(area, cr, slot_x, 52.0, dimm_w, 196.0, &cap, label_size, ram_segs, slot.populated, hovered, p);
        if slot.populated {
            zones.push(HitZone {
                id,
                x: slot_x,
                y: 52.0,
                w: dimm_w,
                h: 224.0,
                tooltip: build_dimm_tooltip(slot, slot_used_bytes, slot_total_bytes, bd, topo.dmidecode_unlocked),
            });
        }
    }
    if slot_count > 4 {
        let bay_center_x = bay_start_x + ((slot_count as f64 - 1.0) * pitch + dimm_w + bank_gap) / 2.0;
        let summary_y = if pitch >= 28.0 { 298.0 } else { 276.0 };
        let summary = if hidden_populated > 0 {
            format!("{} / {} DIMM (+{})", total_pop_count, topo.slots.len(), hidden_populated)
        } else {
            format!("{} / {} DIMM", total_pop_count, topo.slots.len())
        };
        draw_text(area, cr, bay_center_x, summary_y, &summary, 10.5, true, true, p.text_dim, 0.5);
    }

    // Motherboard M.2 NVMe slot (generous 224x120 dual-bar card)
    if let Some(drive) = mb_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 48.0 + dx, 212.0, 226.0, 120.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 48.0 + dx,
            y: 212.0,
            w: 226.0,
            h: 120.0,
            tooltip: build_drive_tooltip(drive),
        });
    }

    // Right-side Storage Bays (spacious 304x152 cards with bold text & 10px bars)
    for (idx, drive) in side_drives.iter().enumerate() {
        let id = format!("drive-{}", idx + 1);
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let (bx, by, bw, bh) = if idx == 0 {
            (566.0, 28.0, 302.0, 154.0)
        } else {
            (566.0, 198.0, 302.0, 154.0)
        };
        draw_desktop_bay_drive(area, cr, bx, by, bw, bh, drive, state.phase, hovered, p);
        zones.push(HitZone {
            id,
            x: bx,
            y: by,
            w: bw,
            h: bh,
            tooltip: build_drive_tooltip(drive),
        });
    }

    // Front intake louvers
    for i in 0..17 {
        rounded_rect(cr, cx + cw - 9.0, cy + 32.0 + i as f64 * 18.0, 4.5, 11.0, 2.0);
        cr.set_source_rgba(p.metal_hi.0, p.metal_hi.1, p.metal_hi.2, 0.50);
        let _ = cr.fill();
    }
}

// ─── Chassis 3: SoC Unified Memory ──────────────────────────────────────────

#[allow(clippy::too_many_arguments)]
fn draw_soc(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    p: &Palette,
    topo: &HardwareTopology,
    bd: &MemoryBreakdown,
    ram_segs: &[(f64, (f64, f64, f64))],
    state: &MapState,
    zones: &mut Vec<HitZone>,
) {
    let (cx, cy, cw, ch) = (56.0, 6.0, 788.0, 368.0);
    rounded_rect(cr, cx, cy, cw, ch, 22.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.5);
    let _ = cr.stroke();

    rounded_rect(cr, cx + 14.0, cy + 14.0, cw - 28.0, ch - 28.0, 15.0);
    set_rgb(cr, p.pcb_bg);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.pcb_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Parallel unified traces
    for i in 0..10 {
        let ty = 64.0 + i as f64 * 12.0;
        let col = if i % 2 == 0 {
            (p.c_app.0, p.c_app.1, p.c_app.2, 0.34)
        } else {
            (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.34)
        };
        draw_polyline(cr, &[(348.0, ty), (434.0, ty)], col, 2.0, false);
    }
    draw_pulse_on_path(cr, &[(348.0, 76.0), (434.0, 76.0)], state.phase, p.c_app, 3.2);
    if bd.zram_disk_size > 0 {
        draw_pulse_on_path(cr, &[(348.0, 136.0), (434.0, 136.0)], (state.phase + 0.45) % 1.0, p.c_zram, 3.2);
    }

    let primary_drive = topo.drives.first();
    let has_swap = primary_drive.is_some_and(|d| d.has_swap());
    let s_trace = &[(252.0, 190.0), (252.0, 224.0)];
    draw_polyline(
        cr,
        s_trace,
        if has_swap {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.40)
        } else {
            p.trace_idle
        },
        2.2,
        true,
    );
    if has_swap {
        draw_pulse_on_path(cr, s_trace, (state.phase + 0.6) % 1.0, p.c_swap, 3.2);
    }

    // SoC Die
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    draw_cpu_block(area, cr, 156.0, 46.0, 192.0, 144.0, "SoC", cpu_hovered, p);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 156.0,
        y: 46.0,
        w: 192.0,
        h: 144.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // Two soldered LPDDR packages with capacity-proportional used/total
    let pop_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_total = bd.total / pop_count as u64;
    let total_populated_bytes = populated_capacity_bytes(&topo.slots, per_total);
    for (idx, slot) in topo.slots.iter().take(2).enumerate() {
        let sy = 48.0 + idx as f64 * 76.0;
        let id = format!("lpddr-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let st_bytes = slot_capacity_bytes(slot, per_total);
        let slot_used = allocate_slot_used_bytes(st_bytes, total_populated_bytes, bd.used, pop_count);
        rounded_rect(cr, 434.0, sy, 310.0, 66.0, 9.0);
        set_rgb(cr, p.module_bg);
        let _ = cr.fill_preserve();
        set_rgba(
            cr,
            if hovered {
                (p.c_app.0, p.c_app.1, p.c_app.2, 0.95)
            } else {
                p.module_stroke
            },
        );
        cr.set_line_width(if hovered { 1.7 } else { 1.2 });
        let _ = cr.stroke();
        draw_text(area, cr, 450.0, sy + 24.0, "LPDDR", 12.0, true, true, p.text_hi, 0.0);
        draw_text(
            area,
            cr,
            728.0,
            sy + 24.0,
            &format_compact_pair(slot_used, st_bytes),
            12.0,
            true,
            true,
            p.text_mid,
            1.0,
        );
        draw_seg_bar_h(cr, 450.0, sy + 34.0, 278.0, 20.0, ram_segs, p);
        zones.push(HitZone {
            id,
            x: 434.0,
            y: sy,
            w: 310.0,
            h: 66.0,
            tooltip: build_dimm_tooltip(slot, slot_used, st_bytes, bd, topo.dmidecode_unlocked),
        });
    }

    // Storage drive with dual bars
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 156.0, 224.0, 588.0, 120.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 156.0,
            y: 224.0,
            w: 588.0,
            h: 120.0,
            tooltip: build_drive_tooltip(drive),
        });
    }
}

// ─── Chassis 4: Virtual Machine Topology ────────────────────────────────────

#[allow(clippy::too_many_arguments)]
fn draw_vm(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    p: &Palette,
    topo: &HardwareTopology,
    bd: &MemoryBreakdown,
    ram_segs: &[(f64, (f64, f64, f64))],
    state: &MapState,
    zones: &mut Vec<HitZone>,
) {
    let (cx, cy, cw, ch) = (56.0, 6.0, 788.0, 368.0);
    rounded_rect(cr, cx, cy, cw, ch, 20.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.5);
    let _ = cr.stroke();

    rounded_rect(cr, cx + 14.0, cy + 14.0, cw - 28.0, ch - 28.0, 14.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_dash(&[6.0, 4.0], 0.0);
    cr.set_line_width(1.2);
    let _ = cr.stroke();
    cr.set_dash(&[], 0.0);

    draw_text(
        area,
        cr,
        cx + 34.0,
        cy + 42.0,
        &topo.chassis_detail,
        12.5,
        true,
        false,
        p.text_mid,
        0.0,
    );

    // vRAM Pool Card
    let ram_hovered = state.hovered_id.as_deref() == Some("vram");
    rounded_rect(cr, cx + 48.0, cy + 58.0, cw - 96.0, 114.0, 12.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    set_rgba(
        cr,
        if ram_hovered {
            (p.c_app.0, p.c_app.1, p.c_app.2, 0.95)
        } else {
            p.module_stroke
        },
    );
    cr.set_line_width(if ram_hovered { 1.7 } else { 1.2 });
    let _ = cr.stroke();

    let vram_title = format!("vRAM · {}", format_usage_pair(bd.used, bd.total));
    draw_text(area, cr, cx + 70.0, cy + 90.0, &vram_title, 14.0, true, true, p.text_hi, 0.0);
    if let Some(ratio) = bd.compression_ratio {
        draw_text(
            area,
            cr,
            cx + cw - 70.0,
            cy + 90.0,
            &format!("ZRAM {:.1}×", ratio),
            12.5,
            true,
            true,
            p.c_zram_fg,
            1.0,
        );
    }
    draw_seg_bar_h(cr, cx + 70.0, cy + 114.0, cw - 140.0, 34.0, ram_segs, p);
    if let Some(slot) = topo.slots.first() {
        zones.push(HitZone {
            id: "vram".to_string(),
            x: cx + 48.0,
            y: cy + 58.0,
            w: cw - 96.0,
            h: 114.0,
            tooltip: build_dimm_tooltip(slot, bd.used, bd.total, bd, false),
        });
    }

    // Swap trace
    let primary_drive = topo.drives.first();
    let has_swap = primary_drive.is_some_and(|d| d.has_swap());
    let trace = &[(VIEW_W / 2.0, cy + 172.0), (VIEW_W / 2.0, cy + 214.0)];
    draw_polyline(
        cr,
        trace,
        if has_swap {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.40)
        } else {
            p.trace_idle
        },
        2.2,
        true,
    );
    if has_swap {
        draw_pulse_on_path(cr, trace, state.phase, p.c_swap, 3.2);
    }

    // VirtIO Disk Card with Dual Bars (Swap + Disk)
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        rounded_rect(cr, cx + 48.0, cy + 214.0, cw - 96.0, 122.0, 12.0);
        set_rgb(cr, p.module_bg);
        let _ = cr.fill_preserve();
        if drive.has_swap() || hovered {
            set_rgb(cr, p.c_swap);
            cr.set_line_width(if hovered { 1.8 } else { 1.4 });
        } else {
            set_rgba(cr, p.module_stroke);
            cr.set_line_width(1.2);
        }
        let _ = cr.stroke();
        draw_text(
            area,
            cr,
            cx + 70.0,
            cy + 240.0,
            drive.media_short_label(),
            13.5,
            true,
            true,
            p.text_hi,
            0.0,
        );
        draw_dual_drive_bars(area, cr, cx + 70.0, cy + 266.0, cw - 140.0, drive, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: cx + 48.0,
            y: cy + 214.0,
            w: cw - 96.0,
            h: 122.0,
            tooltip: build_drive_tooltip(drive),
        });
    }
}

// ─── Reusable Vector Primitives (Crisp, High-Legibility Typography) ─────────

fn draw_dual_drive_bars(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    drive: &DriveTopology,
    p: &Palette,
) {
    // Top bar: Swap space
    let swap_lbl = i18n("Swap");
    let swap_val = if drive.has_swap() {
        format_compact_pair(drive.swap_used_bytes, drive.swap_total_bytes)
    } else {
        i18n("None")
    };
    let swap_frac = if drive.swap_total_bytes > 0 {
        let raw = drive.swap_used_bytes as f64 / drive.swap_total_bytes as f64;
        if drive.swap_used_bytes > 0 {
            raw.clamp(0.03, 1.0)
        } else {
            0.0
        }
    } else {
        0.0
    };
    draw_text(area, cr, x, y, &swap_lbl, 10.8, true, false, p.text_dim, 0.0);
    draw_text(
        area,
        cr,
        x + w,
        y,
        &swap_val,
        11.5,
        true,
        true,
        if drive.has_swap() { p.c_swap_fg } else { p.text_dim },
        1.0,
    );
    let swap_segs = if swap_frac > 0.0 {
        vec![(swap_frac, p.c_swap)]
    } else {
        vec![]
    };
    draw_seg_bar_h(cr, x, y + 6.0, w, 10.0, &swap_segs, p);

    // Bottom bar: Disk filesystem space
    let disk_lbl = i18n("Disk");
    let (disk_val, disk_frac) = if drive.disk_total_bytes > 0 {
        (
            format_compact_pair(drive.disk_used_bytes, drive.disk_total_bytes),
            (drive.disk_used_bytes as f64 / drive.disk_total_bytes as f64).clamp(0.0, 1.0),
        )
    } else {
        (format_compact_bytes(drive.raw_capacity_bytes), 0.0)
    };
    draw_text(area, cr, x, y + 36.0, &disk_lbl, 10.8, true, false, p.text_dim, 0.0);
    draw_text(area, cr, x + w, y + 36.0, &disk_val, 11.5, true, true, p.c_disk_fg, 1.0);
    let disk_segs = if disk_frac > 0.0 {
        vec![(disk_frac, p.c_disk)]
    } else {
        vec![]
    };
    draw_seg_bar_h(cr, x, y + 42.0, w, 10.0, &disk_segs, p);
}

#[allow(clippy::too_many_arguments)]
fn draw_nvme_dual(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    drive: &DriveTopology,
    hovered: bool,
    p: &Palette,
) {
    let active = drive.has_swap();
    if active || hovered {
        rounded_rect(cr, x - 3.0, y - 3.0, w + 6.0, h + 6.0, 10.0);
        cr.set_source_rgba(p.c_swap.0, p.c_swap.1, p.c_swap.2, if hovered { 0.24 } else { 0.14 });
        let _ = cr.fill();
    }
    rounded_rect(cr, x, y, w, h, 8.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if active || hovered {
        set_rgb(cr, p.c_swap);
        cr.set_line_width(if hovered { 1.8 } else { 1.5 });
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.2);
    }
    let _ = cr.stroke();

    // M.2 gold edge pins & mounting standoff only for actual M.2 NVMe sticks
    let is_nvme = drive.media == DriveMedia::Nvme;
    if is_nvme {
        let mut py = y + 12.0;
        while py < y + h - 12.0 {
            rounded_rect(cr, x, py, 5.5, 2.8, 0.6);
            cr.set_source_rgba(p.gold.0, p.gold.1, p.gold.2, 0.85);
            let _ = cr.fill();
            py += 6.2;
        }
        draw_screw(cr, x + w - 10.0, y + h / 2.0, 3.2, p);
    }

    let pad_l = 16.0;
    let pad_r = if is_nvme { 22.0 } else { 16.0 };
    draw_text(
        area,
        cr,
        x + pad_l,
        y + 24.0,
        drive.media_short_label(),
        13.0,
        true,
        true,
        p.text_hi,
        0.0,
    );
    draw_dual_drive_bars(area, cr, x + pad_l, y + 50.0, w - pad_l - pad_r, drive, p);
}

#[allow(clippy::too_many_arguments)]
fn draw_desktop_bay_drive(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    drive: &DriveTopology,
    phase: f64,
    hovered: bool,
    p: &Palette,
) {
    rounded_rect(cr, x, y, w, h, 12.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if drive.has_swap() || hovered {
        set_rgb(cr, if drive.has_swap() { p.c_swap } else { p.c_app });
        cr.set_line_width(1.6);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.2);
    }
    let _ = cr.stroke();

    match drive.media {
        DriveMedia::Hdd | DriveMedia::Bcache => {
            let (px, py) = (x + 54.0, y + h / 2.0);
            cr.arc(px, py, 36.0, 0.0, 2.0 * PI);
            set_rgb(cr, p.chassis_inner);
            let _ = cr.fill_preserve();
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(1.4);
            let _ = cr.stroke();

            // Rotating metallic specular arcs
            let a0 = phase * 2.0 * PI;
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.36);
            cr.set_line_width(2.0);
            cr.arc(px, py, 30.0, a0, a0 + 1.05);
            let _ = cr.stroke();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.22);
            cr.arc(px, py, 30.0, a0 + PI, a0 + PI + 0.9);
            let _ = cr.stroke();

            cr.arc(px, py, 10.0, 0.0, 2.0 * PI);
            set_rgb(cr, p.metal_lo);
            let _ = cr.fill_preserve();
            if drive.media == DriveMedia::Bcache {
                // Subtle SSD-cache accent ring on the spindle hub for hybrid bcache arrays
                set_rgb(cr, p.c_app);
                cr.set_line_width(1.6);
            } else {
                set_rgba(cr, p.slot_stroke);
                cr.set_line_width(1.0);
            }
            let _ = cr.stroke();

            // Actuator arm
            cr.move_to(px + 26.0, py + 34.0);
            cr.line_to(px + 11.0, py + 11.0);
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(3.0);
            cr.set_line_cap(gtk::cairo::LineCap::Round);
            let _ = cr.stroke();
        }
        _ => {
            let top = y + (h - 62.0) / 2.0;
            rounded_rect(cr, x + 20.0, top, 48.0, 62.0, 7.0);
            set_rgb(cr, p.chassis_inner);
            let _ = cr.fill_preserve();
            set_rgba(cr, p.slot_stroke);
            cr.set_line_width(1.1);
            let _ = cr.stroke();
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(2.2);
            for &(dy, len) in &[(18.0, 28.0), (31.0, 20.0), (44.0, 25.0)] {
                cr.move_to(x + 30.0, top + dy);
                cr.line_to(x + 30.0 + len, top + dy);
            }
            let _ = cr.stroke();
        }
    }

    let text_x = if matches!(drive.media, DriveMedia::Hdd | DriveMedia::Bcache) {
        x + 104.0
    } else {
        x + 84.0
    };
    let bar_w = (x + w - 18.0) - text_x;
    draw_text(
        area,
        cr,
        text_x,
        y + 30.0,
        drive.media_short_label(),
        13.5,
        true,
        true,
        p.text_hi,
        0.0,
    );
    draw_dual_drive_bars(area, cr, text_x, y + 60.0, bar_w, drive, p);
}

#[allow(clippy::too_many_arguments)]
fn draw_sodimm_h(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    cap: &str,
    segs: &[(f64, (f64, f64, f64))],
    hovered: bool,
    p: &Palette,
) {
    rounded_rect(cr, x - 2.5, y - 2.5, w + 5.0, h + 5.0, 8.5);
    cr.set_source_rgba(p.c_app.0, p.c_app.1, p.c_app.2, if hovered { 0.22 } else { 0.08 });
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 7.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.7);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.2);
    }
    let _ = cr.stroke();

    // Retention clips
    set_rgb(cr, p.metal_hi);
    cr.set_line_width(2.0);
    cr.move_to(x - 5.0, y + 10.0);
    cr.line_to(x, y + 10.0);
    cr.line_to(x, y + h - 10.0);
    cr.line_to(x - 5.0, y + h - 10.0);
    cr.move_to(x + w + 5.0, y + 10.0);
    cr.line_to(x + w, y + 10.0);
    cr.line_to(x + w, y + h - 10.0);
    cr.line_to(x + w + 5.0, y + h - 10.0);
    let _ = cr.stroke();

    // Gold edge pins with key notch
    let mut px = x + 16.0;
    while px < x + w - 16.0 {
        if (px - (x + w * 0.42)).abs() > 6.0 {
            rounded_rect(cr, px, y + h - 5.5, 3.4, 5.5, 0.8);
            cr.set_source_rgba(p.gold.0, p.gold.1, p.gold.2, 0.84);
            let _ = cr.fill();
        }
        px += 6.4;
    }

    draw_text(area, cr, x + 14.0, y + 20.0, "RAM", 11.5, true, true, p.text_mid, 0.0);
    draw_text(area, cr, x + w - 14.0, y + 20.0, cap, 12.0, true, true, p.text_hi, 1.0);
    draw_seg_bar_h(cr, x + 14.0, y + 29.0, w - 28.0, h - 40.0, segs, p);
}

#[allow(clippy::too_many_arguments)]
fn draw_dimm_v(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    cap: &str,
    label_size: f64,
    segs: &[(f64, (f64, f64, f64))],
    populated: bool,
    hovered: bool,
    p: &Palette,
) {
    let radius = (w * 0.13).clamp(2.0, 5.5);
    let clip_inset = (w * 0.10).clamp(1.0, 4.0);
    let clip_h = (w * 0.16).clamp(4.0, 6.0);

    if !populated {
        rounded_rect(cr, x, y, w, h, radius);
        set_rgb(cr, p.slot_empty);
        let _ = cr.fill_preserve();
        set_rgba(cr, p.slot_stroke);
        cr.set_dash(&[4.0, 3.0], 0.0);
        cr.set_line_width(if w < 18.0 { 0.9 } else { 1.1 });
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);
        rounded_rect(cr, x + clip_inset, y - clip_h, (w - clip_inset * 2.0).max(2.0), clip_h, 1.5);
        set_rgb(cr, p.metal_lo);
        let _ = cr.fill();
        rounded_rect(cr, x + clip_inset, y + h, (w - clip_inset * 2.0).max(2.0), clip_h, 1.5);
        let _ = cr.fill();
        return;
    }

    let halo = if w < 18.0 { 1.5 } else { 2.5 };
    rounded_rect(cr, x - halo, y - halo, w + halo * 2.0, h + halo * 2.0, radius + 1.5);
    cr.set_source_rgba(p.c_app.0, p.c_app.1, p.c_app.2, if hovered { 0.24 } else { 0.11 });
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, radius);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.6);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(if w < 18.0 { 1.0 } else { 1.3 });
    }
    let _ = cr.stroke();

    rounded_rect(cr, x + clip_inset, y - clip_h, (w - clip_inset * 2.0).max(2.0), clip_h, 1.5);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill();
    rounded_rect(cr, x + clip_inset, y + h, (w - clip_inset * 2.0).max(2.0), clip_h, 1.5);
    let _ = cr.fill();

    let bar_inset = (w * 0.14).clamp(1.8, 6.0);
    let bar_w = (w - bar_inset * 2.0).max(3.0);
    draw_seg_bar_v(cr, x + bar_inset, y + 10.0, bar_w, h - 20.0, segs, p);
    if !cap.is_empty() {
        draw_text(area, cr, x + w / 2.0, y + h + 24.0, cap, label_size, true, true, p.text_hi, 0.5);
    }
}

fn draw_seg_bar_h(
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    segs: &[(f64, (f64, f64, f64))],
    p: &Palette,
) {
    cr.save().ok();
    rounded_rect(cr, x, y, w, h, 4.5);
    set_rgba(cr, p.c_free);
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 4.5);
    cr.clip();

    let mut cur = x;
    for (idx, &(frac, col)) in segs.iter().enumerate() {
        let sw = (w * frac.clamp(0.0, 1.0)).max(0.0);
        if sw > 0.6 {
            set_rgb(cr, col);
            cr.rectangle(cur, y, sw, h);
            let _ = cr.fill();
            if idx > 0 {
                set_rgb(cr, p.module_bg);
                cr.set_line_width(1.4);
                cr.move_to(cur, y);
                cr.line_to(cur, y + h);
                let _ = cr.stroke();
            }
            cur += sw;
        }
    }
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.13);
    cr.rectangle(x, y, w, h * 0.34);
    let _ = cr.fill();
    cr.restore().ok();
}

fn draw_seg_bar_v(
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    segs: &[(f64, (f64, f64, f64))],
    p: &Palette,
) {
    cr.save().ok();
    rounded_rect(cr, x, y, w, h, 4.5);
    set_rgba(cr, p.c_free);
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 4.5);
    cr.clip();

    let mut cur_bottom = y + h;
    for (idx, &(frac, col)) in segs.iter().enumerate() {
        let sh = (h * frac.clamp(0.0, 1.0)).max(0.0);
        if sh > 0.6 {
            let top = cur_bottom - sh;
            set_rgb(cr, col);
            cr.rectangle(x, top, w, sh);
            let _ = cr.fill();
            if idx > 0 {
                set_rgb(cr, p.module_bg);
                cr.set_line_width(1.4);
                cr.move_to(x, cur_bottom);
                cr.line_to(x + w, cur_bottom);
                let _ = cr.stroke();
            }
            cur_bottom = top;
        }
    }
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.12);
    cr.rectangle(x, y, w * 0.30, h);
    let _ = cr.fill();
    cr.restore().ok();
}

#[allow(clippy::too_many_arguments)]
fn draw_cpu_block(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    label: &str,
    hovered: bool,
    p: &Palette,
) {
    rounded_rect(cr, x, y, w, h, 12.0);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.8);
    } else {
        set_rgba(cr, p.chassis_stroke);
        cr.set_line_width(1.3);
    }
    let _ = cr.stroke();

    let pad_x = w * 0.16;
    let pad_y = h * 0.20;
    rounded_rect(cr, x + pad_x, y + pad_y, w - pad_x * 2.0, h - pad_y * 2.0, 7.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgb(cr, p.c_app);
    cr.set_line_width(1.2);
    let _ = cr.stroke();

    draw_text(area, cr, x + w / 2.0, y + h / 2.0 + 5.0, label, 14.0, true, true, p.text_hi, 0.5);
    for &(sx, sy) in &[
        (x + 10.0, y + 10.0),
        (x + w - 10.0, y + 10.0),
        (x + 10.0, y + h - 10.0),
        (x + w - 10.0, y + h - 10.0),
    ] {
        draw_screw(cr, sx, sy, 2.3, p);
    }
}

fn draw_fan(cr: &gtk::cairo::Context, cx: f64, cy: f64, r: f64, angle_offset: f64, p: &Palette) {
    cr.arc(cx, cy, r, 0.0, 2.0 * PI);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.2);
    let _ = cr.stroke();

    cr.arc(cx, cy, r - 5.0, 0.0, 2.0 * PI);
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(0.9);
    let _ = cr.stroke();

    let blades = 11;
    cr.set_source_rgba(p.metal_hi.0, p.metal_hi.1, p.metal_hi.2, 0.70);
    cr.set_line_width(2.2);
    cr.set_line_cap(gtk::cairo::LineCap::Round);
    for i in 0..blades {
        let a = angle_offset + (2.0 * PI * i as f64) / blades as f64;
        let x1 = cx + r * 0.30 * a.cos();
        let y1 = cy + r * 0.30 * a.sin();
        let xc = cx + r * 0.65 * (a + 0.24).cos();
        let yc = cy + r * 0.65 * (a + 0.24).sin();
        let x2 = cx + r * 0.87 * (a + 0.36).cos();
        let y2 = cy + r * 0.87 * (a + 0.36).sin();
        cr.move_to(x1, y1);
        cr.curve_to(xc, yc, xc, yc, x2, y2);
        let _ = cr.stroke();
    }

    cr.arc(cx, cy, r * 0.26, 0.0, 2.0 * PI);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();
}

fn draw_heatpipe(
    cr: &gtk::cairo::Context,
    x1: f64,
    y_outer: f64,
    x2: f64,
    width: f64,
    alpha: f64,
    p: &Palette,
) {
    let y_mid = y_outer - 12.0;
    cr.move_to(x1, y_outer);
    cr.curve_to(x1 + 60.0, y_outer, x1 + 95.0, y_mid, x1 + 150.0, y_mid);
    cr.line_to(x2 - 150.0, y_mid);
    cr.curve_to(x2 - 95.0, y_mid, x2 - 60.0, y_outer, x2, y_outer);
    cr.set_source_rgba(p.copper_hi.0, p.copper_hi.1, p.copper_hi.2, alpha);
    cr.set_line_width(width);
    cr.set_line_cap(gtk::cairo::LineCap::Round);
    let _ = cr.stroke();

    cr.move_to(x1, y_outer + 1.5);
    cr.curve_to(x1 + 60.0, y_outer + 1.5, x1 + 95.0, y_mid + 1.5, x1 + 150.0, y_mid + 1.5);
    cr.line_to(x2 - 150.0, y_mid + 1.5);
    cr.curve_to(x2 - 95.0, y_mid + 1.5, x2 - 60.0, y_outer + 1.5, x2, y_outer + 1.5);
    cr.set_source_rgba(p.copper_lo.0, p.copper_lo.1, p.copper_lo.2, alpha * 0.55);
    cr.set_line_width(width * 0.35);
    let _ = cr.stroke();
}

fn draw_screw(cr: &gtk::cairo::Context, x: f64, y: f64, r: f64, p: &Palette) {
    cr.arc(x, y, r, 0.0, 2.0 * PI);
    set_rgb(cr, p.metal_lo);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(0.8);
    let _ = cr.stroke();

    set_rgb(cr, p.text_dim);
    cr.set_line_width(0.8);
    cr.move_to(x - r * 0.5, y);
    cr.line_to(x + r * 0.5, y);
    cr.move_to(x, y - r * 0.5);
    cr.line_to(x, y + r * 0.5);
    let _ = cr.stroke();
}

fn draw_polyline(
    cr: &gtk::cairo::Context,
    pts: &[(f64, f64)],
    rgba: (f64, f64, f64, f64),
    width: f64,
    dashed: bool,
) {
    if pts.len() < 2 {
        return;
    }
    set_rgba(cr, rgba);
    cr.set_line_width(width);
    if dashed {
        cr.set_dash(&[5.0, 3.0], 0.0);
    }
    cr.move_to(pts[0].0, pts[0].1);
    for &(px, py) in &pts[1..] {
        cr.line_to(px, py);
    }
    let _ = cr.stroke();
    if dashed {
        cr.set_dash(&[], 0.0);
    }
}

fn draw_pulse_on_path(
    cr: &gtk::cairo::Context,
    pts: &[(f64, f64)],
    t: f64,
    color: (f64, f64, f64),
    r: f64,
) {
    if pts.len() < 2 {
        return;
    }
    let mut seg_lens = Vec::with_capacity(pts.len() - 1);
    let mut total_len = 0.0;
    for w in pts.windows(2) {
        let len = ((w[1].0 - w[0].0).powi(2) + (w[1].1 - w[0].1).powi(2)).sqrt();
        seg_lens.push(len);
        total_len += len;
    }
    if total_len <= 0.01 {
        return;
    }
    let mut dist = t.clamp(0.0, 1.0) * total_len;
    let mut pos = pts[0];
    for (i, &len) in seg_lens.iter().enumerate() {
        if dist <= len || i == seg_lens.len() - 1 {
            let frac = if len > 0.0 { (dist / len).clamp(0.0, 1.0) } else { 0.0 };
            pos = (
                pts[i].0 + (pts[i + 1].0 - pts[i].0) * frac,
                pts[i].1 + (pts[i + 1].1 - pts[i].1) * frac,
            );
            break;
        }
        dist -= len;
    }

    cr.set_source_rgba(color.0, color.1, color.2, 0.24);
    cr.arc(pos.0, pos.1, r * 2.4, 0.0, 2.0 * PI);
    let _ = cr.fill();
    set_rgb(cr, color);
    cr.arc(pos.0, pos.1, r, 0.0, 2.0 * PI);
    let _ = cr.fill();
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.85);
    cr.arc(pos.0, pos.1, r * 0.45, 0.0, 2.0 * PI);
    let _ = cr.fill();
}

fn rounded_rect(cr: &gtk::cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
    let r = r.min(w / 2.0).min(h / 2.0).max(0.0);
    cr.new_sub_path();
    cr.arc(x + w - r, y + r, r, -PI / 2.0, 0.0);
    cr.arc(x + w - r, y + h - r, r, 0.0, PI / 2.0);
    cr.arc(x + r, y + h - r, r, PI / 2.0, PI);
    cr.arc(x + r, y + r, r, PI, 3.0 * PI / 2.0);
    cr.close_path();
}

#[allow(clippy::too_many_arguments)]
fn draw_text(
    area: &gtk::DrawingArea,
    cr: &gtk::cairo::Context,
    x: f64,
    y_baseline: f64,
    text: &str,
    size_pt: f64,
    bold: bool,
    mono: bool,
    color: (f64, f64, f64),
    align_x: f64,
) {
    let layout = area.create_pango_layout(Some(text));
    let mut desc = pango::FontDescription::new();
    desc.set_family(if mono { "monospace" } else { "sans-serif" });
    desc.set_weight(if bold {
        pango::Weight::Bold
    } else {
        pango::Weight::Normal
    });
    desc.set_absolute_size(size_pt * pango::SCALE as f64);
    layout.set_font_description(Some(&desc));

    let (pw, ph) = layout.pixel_size();
    let dx = x - pw as f64 * align_x;
    let dy = y_baseline - ph as f64 * 0.82;
    set_rgb(cr, color);
    cr.move_to(dx, dy);
    pangocairo::functions::show_layout(cr, &layout);
}

fn set_rgb(cr: &gtk::cairo::Context, (r, g, b): (f64, f64, f64)) {
    cr.set_source_rgb(r, g, b);
}

fn set_rgba(cr: &gtk::cairo::Context, (r, g, b, a): (f64, f64, f64, f64)) {
    cr.set_source_rgba(r, g, b, a);
}

// ─── Structured Hover Tooltips ──────────────────────────────────────────────

fn build_cpu_tooltip(topo: &HardwareTopology) -> String {
    let mut lines = vec![
        topo.cpu_model.clone(),
        i18n_fmt(&i18n("Threads: {0}"), &[&topo.cpu_threads.to_string()]),
    ];
    if let Some(temp) = topo.cpu_temp_c {
        lines.push(i18n_fmt(
            &i18n("Temperature: {0} °C"),
            &[&format!("{:.0}", temp)],
        ));
    }
    lines.join("\n")
}

fn build_zram_tooltip(bd: &MemoryBreakdown) -> String {
    if bd.zram_disk_size == 0 {
        return i18n("ZRAM is not configured");
    }
    let mut lines = vec![i18n_fmt(
        &i18n("ZRAM pool: {0}"),
        &[&format_usage_pair(bd.zram_used_bytes, bd.zram_disk_size)],
    )];
    if bd.zram_in_ram > 0 && bd.zram_orig_data >= 1024 * 1024 {
        lines.push(i18n_fmt(
            &i18n("Physical RAM used: {0} (stores {1})"),
            &[
                &format_compact_bytes(bd.zram_in_ram),
                &format_compact_bytes(bd.zram_orig_data),
            ],
        ));
    }
    if let Some(ratio) = bd.compression_ratio {
        lines.push(i18n_fmt(
            &i18n("Compression ratio: {0}×"),
            &[&format!("{:.2}", ratio)],
        ));
    }
    lines.join("\n")
}

fn build_battery_tooltip(bat: &crate::swap::hardware_topology::BatteryTelemetry) -> String {
    let mut lines = vec![format!("{} · {}%", bat.status, bat.percent)];
    if let Some(w) = bat.power_watts {
        lines.push(i18n_fmt(
            &i18n("Power draw: {0} W"),
            &[&format!("{:.1}", w)],
        ));
    }
    if let Some(health) = bat.health_percent {
        lines.push(i18n_fmt(&i18n("Battery health: {0}%"), &[&health.to_string()]));
    }
    if let Some(cycles) = bat.cycles {
        lines.push(i18n_fmt(&i18n("Charge cycles: {0}"), &[&cycles.to_string()]));
    }
    lines.join("\n")
}

fn build_dimm_tooltip(
    slot: &DimmSlotVisual,
    per_slot_used: u64,
    per_slot_total: u64,
    bd: &MemoryBreakdown,
    unlocked: bool,
) -> String {
    let mut lines = vec![slot.locator.clone()];
    lines.push(i18n_fmt(
        &i18n("Usage: {0}"),
        &[&format_usage_pair(per_slot_used, per_slot_total)],
    ));
    if !slot.ram_type.is_empty() {
        let speed = if slot.speed_mts > 0 {
            format!(" · {} MT/s", slot.speed_mts)
        } else {
            String::new()
        };
        lines.push(format!("{}{}", slot.ram_type, speed));
    }
    if !slot.manufacturer.is_empty() {
        lines.push(i18n_fmt(&i18n("Vendor: {0}"), &[&slot.manufacturer]));
    }
    if !slot.part_number.is_empty() {
        lines.push(i18n_fmt(&i18n("Part: {0}"), &[&slot.part_number]));
    }
    if bd.zram_in_ram > 0 && bd.zram_orig_data >= 1024 * 1024 {
        lines.push(i18n_fmt(
            &i18n("ZRAM in RAM: {0} → {1}"),
            &[
                &format_compact_bytes(bd.zram_in_ram),
                &format_compact_bytes(bd.zram_orig_data),
            ],
        ));
    }
    if !unlocked && slot.ram_type != "Virtual" {
        lines.push(i18n("Click “Unlock DIMM details” for speed & vendor"));
    }
    lines.join("\n")
}

fn build_drive_tooltip(drive: &DriveTopology) -> String {
    let mut lines = vec![format!(
        "{} (/dev/{})",
        drive.model, drive.block_name
    )];
    if drive.has_swap() {
        lines.push(i18n_fmt(
            &i18n("Swap: {0} ({1})"),
            &[
                &format_usage_pair(drive.swap_used_bytes, drive.swap_total_bytes),
                &drive.swap_paths.join(", "),
            ],
        ));
    } else {
        lines.push(i18n("Swap: None"));
    }
    if drive.disk_total_bytes > 0 {
        lines.push(i18n_fmt(
            &i18n("Disk space: {0}"),
            &[&format_usage_pair(
                drive.disk_used_bytes,
                drive.disk_total_bytes,
            )],
        ));
    }
    if !drive.mount_points.is_empty() {
        lines.push(i18n_fmt(
            &i18n("Mounted: {0}"),
            &[&drive.mount_points.join(", ")],
        ));
    }
    lines.join("\n")
}

/// Choose which DIMM slots to render on the desktop/server motherboard schematic.
///
/// - For boards with up to 24 SMBIOS slots (`slots.len() <= 24`, covering 2/4-slot consumer
///   boards as well as 8/12/16/24-slot dual-socket servers like Dell PowerEdge R750xs),
///   preserve every physical slot in exact SMBIOS order (populated + empty) and scale stick
///   width slimly so the entire bank layout stays faithful.
/// - For boards exceeding 24 slots (e.g. 32-slot servers), show populated modules (up to 24)
///   and return the remainder count so total capacity is never silently truncated.
fn select_desktop_display_slots(slots: &[DimmSlotVisual]) -> (Vec<&DimmSlotVisual>, usize) {
    if slots.len() <= 24 {
        return (slots.iter().collect(), 0);
    }
    let populated: Vec<&DimmSlotVisual> = slots.iter().filter(|s| s.populated).collect();
    if populated.is_empty() {
        return (slots.iter().take(24).collect(), 0);
    }
    let visible: Vec<&DimmSlotVisual> = populated.iter().copied().take(24).collect();
    let hidden = populated.len().saturating_sub(visible.len());
    (visible, hidden)
}

fn slot_capacity_bytes(slot: &DimmSlotVisual, fallback_bytes: u64) -> u64 {
    if slot.size_gb > 0 {
        slot.size_gb as u64 * 1024 * 1024 * 1024
    } else {
        fallback_bytes
    }
}

fn populated_capacity_bytes(slots: &[DimmSlotVisual], fallback_per_slot: u64) -> u64 {
    slots
        .iter()
        .filter(|s| s.populated)
        .map(|s| slot_capacity_bytes(s, fallback_per_slot))
        .sum()
}

/// Allocate system-wide RAM usage across populated DIMM slots proportionally by capacity,
/// preventing impossible overflow labels (e.g. `9.0 / 8G`) on mixed-capacity kits (8G + 16G).
fn allocate_slot_used_bytes(
    slot_total_bytes: u64,
    total_populated_bytes: u64,
    total_used_bytes: u64,
    populated_count: usize,
) -> u64 {
    if slot_total_bytes == 0 {
        return 0;
    }
    if total_populated_bytes > 0 {
        ((total_used_bytes as u128 * slot_total_bytes as u128) / total_populated_bytes as u128)
            .min(slot_total_bytes as u128) as u64
    } else {
        (total_used_bytes / populated_count.max(1) as u64).min(slot_total_bytes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_slot(locator: &str, size_gb: u32) -> DimmSlotVisual {
        DimmSlotVisual {
            locator: locator.to_string(),
            populated: size_gb > 0,
            size_gb,
            speed_mts: if size_gb > 0 { 2933 } else { 0 },
            manufacturer: String::new(),
            part_number: String::new(),
            ram_type: if size_gb > 0 { "DDR4".to_string() } else { String::new() },
        }
    }

    #[test]
    fn desktop_slot_selection_preserves_2_and_4_slot_physical_positions() {
        let slots = vec![
            mk_slot("DIMM A1", 0),
            mk_slot("DIMM A2", 16),
            mk_slot("DIMM B1", 0),
            mk_slot("DIMM B2", 16),
        ];
        let (vis, hidden) = select_desktop_display_slots(&slots);
        assert_eq!(hidden, 0);
        assert_eq!(vis.len(), 4);
        assert!(!vis[0].populated && vis[1].populated && !vis[2].populated && vis[3].populated);
    }

    #[test]
    fn server_16_and_24_slot_selection_preserves_all_physical_slots_and_banks() {
        // Mirrors Dell PowerEdge R750xs: 16 physical slots (A1/A2 + 6 empty + B1/B2 + 6 empty)
        let mut slots16 = Vec::new();
        for prefix in ["A", "B"] {
            for idx in 1..=8 {
                let gb = if idx <= 2 { 32 } else { 0 };
                slots16.push(mk_slot(&format!("{prefix}{idx}"), gb));
            }
        }
        let (vis16, hidden16) = select_desktop_display_slots(&slots16);
        assert_eq!(hidden16, 0);
        assert_eq!(vis16.len(), 16);
        let pop_locators: Vec<&str> = vis16.iter().filter(|s| s.populated).map(|s| s.locator.as_str()).collect();
        assert_eq!(pop_locators, vec!["A1", "A2", "B1", "B2"]);
        let total_gb: u32 = vis16.iter().map(|s| s.size_gb).sum();
        assert_eq!(total_gb, 128);

        // 24-slot enterprise server preserves all 24 physical slots
        let slots24: Vec<DimmSlotVisual> = (1..=24)
            .map(|i| mk_slot(&format!("DIMM{i}"), if i % 3 == 1 { 32 } else { 0 }))
            .collect();
        let (vis24, hidden24) = select_desktop_display_slots(&slots24);
        assert_eq!(vis24.len(), 24);
        assert_eq!(hidden24, 0);
    }

    #[test]
    fn server_over_24_populated_slots_caps_at_24_and_reports_remainder() {
        let slots: Vec<DimmSlotVisual> = (1..=32).map(|i| mk_slot(&format!("DIMM{i}"), 32)).collect();
        let (vis, hidden) = select_desktop_display_slots(&slots);
        assert_eq!(vis.len(), 24);
        assert_eq!(hidden, 8);
    }

    #[test]
    fn mixed_capacity_dimms_allocate_usage_proportionally_without_overflow() {
        let gib: u64 = 1024 * 1024 * 1024;
        let slots = vec![mk_slot("DIMM A", 8), mk_slot("DIMM B", 16)];
        let total_pop = populated_capacity_bytes(&slots, 12 * gib);
        assert_eq!(total_pop, 24 * gib);

        // 18 GiB used on 8 GiB + 16 GiB kit -> 6 GiB on 8G stick, 12 GiB on 16G stick (never 9.0/8G!)
        let used_8 = allocate_slot_used_bytes(8 * gib, total_pop, 18 * gib, 2);
        let used_16 = allocate_slot_used_bytes(16 * gib, total_pop, 18 * gib, 2);
        assert_eq!(used_8, 6 * gib);
        assert_eq!(used_16, 12 * gib);
        assert!(used_8 <= 8 * gib);
        assert!(used_16 <= 16 * gib);

        // Even if total_used_bytes exceeds reported populated bytes, clamp to slot capacity
        let clamped = allocate_slot_used_bytes(8 * gib, 16 * gib, 20 * gib, 2);
        assert_eq!(clamped, 8 * gib);
    }
}
