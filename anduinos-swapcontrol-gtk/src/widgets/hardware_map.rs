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
//! Includes gentle low-CPU animations (bus data-flow pulses, fan spin, HDD platter
//! sweep) that automatically pause when hidden or unfocused, plus hover highlighting
//! and native GTK tooltips showing detailed hardware specs.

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
            text_hi: (0.929, 0.949, 0.973),
            text_mid: (0.584, 0.643, 0.737),
            text_dim: (0.392, 0.455, 0.545),
            c_app: glass::COLOR_APP_DARK,
            c_zram: glass::COLOR_ZRAM_DARK,
            c_zram_fg: (0.753, 0.518, 0.847),
            c_cache: glass::COLOR_CACHE_DARK,
            c_free: (1.0, 1.0, 1.0, 0.07),
            c_swap: glass::COLOR_SWAP_DARK,
            c_swap_fg: (0.898, 0.647, 0.039),
            c_disk: glass::COLOR_DISK_DARK,
            c_disk_fg: (0.624, 0.694, 0.769),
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
            text_mid: (0.298, 0.357, 0.447),
            text_dim: (0.435, 0.498, 0.588),
            c_app: glass::COLOR_APP_LIGHT,
            c_zram: glass::COLOR_ZRAM_LIGHT,
            c_zram_fg: (0.478, 0.192, 0.576),
            c_cache: glass::COLOR_CACHE_LIGHT,
            c_free: (0.059, 0.090, 0.165, 0.08),
            c_swap: glass::COLOR_SWAP_LIGHT,
            c_swap_fg: (0.651, 0.431, 0.0),
            c_disk: glass::COLOR_DISK_LIGHT,
            c_disk_fg: (0.298, 0.373, 0.447),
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

    impl WidgetImpl for HardwareMap {}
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
        self.set_content_width(720);
        self.set_content_height(312);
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

        // Gentle ~25 FPS animation, automatically paused when hidden/unfocused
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
    let (cx, cy, cw, ch) = (26.0, 12.0, 848.0, 356.0);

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

    // Rubber feet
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
        (cx + 26.0, cy + 26.0),
        (cx + cw - 26.0, cy + 26.0),
        (cx + 26.0, cy + ch - 26.0),
        (cx + cw - 26.0, cy + ch - 26.0),
    ] {
        draw_screw(cr, sx, sy, 3.0, p);
    }

    // Main motherboard PCB (top half)
    rounded_rect(cr, cx + 28.0, cy + 28.0, cw - 56.0, 172.0, 12.0);
    set_rgb(cr, p.pcb_bg);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.pcb_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Bus traces: CPU <-> RAM and CPU -> NVMe
    let has_zram = bd.zram_disk_size > 0;
    let primary_drive = topo.drives.first();
    let has_disk_swap = primary_drive.is_some_and(|d| d.has_swap());

    let ram_trace = &[(390.0, 134.0), (390.0, 176.0), (492.0, 176.0), (492.0, 232.0)];
    draw_polyline(cr, ram_trace, (p.c_app.0, p.c_app.1, p.c_app.2, 0.30), 2.0, false);
    draw_pulse_on_path(cr, ram_trace, state.phase, p.c_app, 3.2);

    let zram_trace = &[(404.0, 134.0), (404.0, 166.0), (520.0, 166.0), (520.0, 232.0)];
    let zram_trace_col = if has_zram {
        (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.34)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, zram_trace, zram_trace_col, 2.0, false);
    if has_zram {
        draw_pulse_on_path(cr, zram_trace, (state.phase + 0.45) % 1.0, p.c_zram, 3.0);
    }

    let swap_trace = &[(538.0, 106.0), (664.0, 106.0), (664.0, 194.0), (742.0, 194.0), (742.0, 238.0)];
    let swap_trace_col = if has_disk_swap {
        (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.36)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, swap_trace, swap_trace_col, 1.8, true);
    if has_disk_swap {
        draw_pulse_on_path(cr, swap_trace, (state.phase + 0.72) % 1.0, p.c_swap, 2.9);
    }

    // Dual copper heatpipes
    draw_heatpipe(cr, 154.0, 96.0, 706.0, 11.0, 0.80, p);
    draw_heatpipe(cr, 154.0, 111.0, 706.0, 7.0, 0.62, p);

    // Twin cooling fans
    let fan_angle = state.phase * 2.0 * PI;
    let fan0 = topo.fan_rpms.first().copied();
    let fan1 = topo.fan_rpms.get(1).copied().or(fan0);
    draw_fan(cr, 142.0, 104.0, 48.0, if fan0.is_some() { fan_angle } else { 0.0 }, p);
    if let Some(rpm) = fan0 {
        draw_text(area, cr, 142.0, 166.0, &format!("{rpm} RPM"), 9.5, false, true, p.text_dim, 0.5);
        zones.push(HitZone {
            id: "fan0".to_string(),
            x: 92.0,
            y: 54.0,
            w: 100.0,
            h: 118.0,
            tooltip: format!("{}: {} RPM", i18n("Cooling Fan"), rpm),
        });
    }
    draw_fan(cr, 758.0, 104.0, 48.0, if fan1.is_some() { -fan_angle } else { 0.0 }, p);
    if let Some(rpm) = fan1 {
        draw_text(area, cr, 758.0, 166.0, &format!("{rpm} RPM"), 9.5, false, true, p.text_dim, 0.5);
        zones.push(HitZone {
            id: "fan1".to_string(),
            x: 708.0,
            y: 54.0,
            w: 100.0,
            h: 118.0,
            tooltip: format!("{}: {} RPM", i18n("Cooling Fan"), rpm),
        });
    }

    // CPU die
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    draw_cpu_block(area, cr, 336.0, 66.0, 96.0, 68.0, "CPU", cpu_hovered, p);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 336.0,
        y: 66.0,
        w: 96.0,
        h: 68.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // ZRAM compression chip
    let zram_hovered = state.hovered_id.as_deref() == Some("zram");
    rounded_rect(cr, 456.0, 72.0, 84.0, 56.0, 8.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if has_zram || zram_hovered {
        set_rgb(cr, p.c_zram);
        cr.set_line_width(if zram_hovered { 1.7 } else { 1.2 });
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.1);
    }
    let _ = cr.stroke();
    draw_text(area, cr, 498.0, 95.0, "ZRAM", 9.5, true, true, p.text_mid, 0.5);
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
        498.0,
        112.0,
        &zram_badge,
        12.0,
        true,
        true,
        if has_zram { p.c_zram_fg } else { p.text_dim },
        0.5,
    );
    zones.push(HitZone {
        id: "zram".to_string(),
        x: 456.0,
        y: 72.0,
        w: 84.0,
        h: 56.0,
        tooltip: build_zram_tooltip(bd),
    });

    // Battery pack (bottom-left)
    let (bx, by, bw, bh) = (cx + 28.0, cy + 214.0, 318.0, 114.0);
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
        cr.set_source_rgba(p.c_cache.0, p.c_cache.1, p.c_cache.2, 0.10);
        let _ = cr.fill();
        draw_text(
            area,
            cr,
            bx + bw / 2.0,
            by + bh / 2.0 + 5.0,
            &format!("{}%", bat.percent),
            16.0,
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
    // Cell dividers
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    cr.move_to(bx + bw / 3.0, by + 12.0);
    cr.line_to(bx + bw / 3.0, by + bh - 12.0);
    cr.move_to(bx + bw * 2.0 / 3.0, by + 12.0);
    cr.line_to(bx + bw * 2.0 / 3.0, by + bh - 12.0);
    let _ = cr.stroke();

    // Dual Horizontal SO-DIMM sticks (bottom-middle)
    let populated_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_slot_used = bd.used / populated_count as u64;
    let per_slot_total = bd.total / populated_count as u64;
    for (idx, slot) in topo.slots.iter().take(2).enumerate() {
        let sy = 232.0 + idx as f64 * 62.0;
        let id = format!("ram-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let slot_total_bytes = if slot.size_gb > 0 {
            slot.size_gb as u64 * 1024 * 1024 * 1024
        } else {
            per_slot_total
        };
        let cap_label = format_compact_pair(per_slot_used, slot_total_bytes);
        draw_sodimm_h(area, cr, 396.0, sy, 224.0, 54.0, &cap_label, ram_segs, hovered, p);
        zones.push(HitZone {
            id,
            x: 396.0,
            y: sy,
            w: 224.0,
            h: 54.0,
            tooltip: build_dimm_tooltip(slot, per_slot_used, slot_total_bytes, bd, topo.dmidecode_unlocked),
        });
    }

    // Primary M.2 NVMe / Drive (bottom-right) with Dual Bars (Swap + Disk)
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 640.0, 236.0, 206.0, 84.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 640.0,
            y: 236.0,
            w: 206.0,
            h: 84.0,
            tooltip: build_drive_tooltip(drive),
        });
    }
}

// ─── Chassis 2: Desktop Mid-Tower Open Side-Panel (No PCIe GPU) ─────────────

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
    let (cx, cy, cw, ch) = (26.0, 12.0, 848.0, 356.0);

    rounded_rect(cr, cx, cy, cw, ch, 18.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.chassis_stroke);
    cr.set_line_width(1.6);
    let _ = cr.stroke();

    rounded_rect(cr, cx + 14.0, cy + 14.0, cw - 28.0, ch - 28.0, 12.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Find primary M.2 NVMe (or first drive) for motherboard slot, rest for right bays.
    // When there are no secondary SATA/HDD bays (e.g. modern single-NVMe mini-PCs),
    // horizontally center the ATX motherboard inside the open case so there is no
    // awkward empty void on the right side.
    let mb_drive = topo.drives.first();
    let side_drives: Vec<&DriveTopology> = topo.drives.iter().skip(1).take(2).collect();
    let dx = if side_drives.is_empty() { 159.0 } else { 0.0 };

    // ATX Motherboard (clean, zero PCIe GPU clutter)
    rounded_rect(cr, cx + 30.0 + dx, cy + 26.0, 470.0, 266.0, 10.0);
    set_rgb(cr, p.pcb_bg);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.pcb_stroke);
    cr.set_line_width(1.1);
    let _ = cr.stroke();

    for &(sx, sy) in &[
        (cx + 40.0 + dx, cy + 36.0),
        (cx + 490.0 + dx, cy + 36.0),
        (cx + 40.0 + dx, cy + 282.0),
        (cx + 490.0 + dx, cy + 282.0),
    ] {
        draw_screw(cr, sx, sy, 2.4, p);
    }

    // Rear I/O shroud
    rounded_rect(cr, cx + 38.0 + dx, cy + 44.0, 24.0, 130.0, 5.0);
    set_rgb(cr, p.chassis_outer);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    let has_zram = bd.zram_disk_size > 0;
    let mb_has_swap = mb_drive.is_some_and(|d| d.has_swap());

    // Traces
    let t_ram = &[(242.0 + dx, 114.0), (326.0 + dx, 114.0)];
    draw_polyline(cr, t_ram, (p.c_app.0, p.c_app.1, p.c_app.2, 0.30), 2.0, false);
    draw_pulse_on_path(cr, t_ram, state.phase, p.c_app, 3.2);

    let t_zram = &[(242.0 + dx, 128.0), (326.0 + dx, 128.0)];
    let zc = if has_zram {
        (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.34)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, t_zram, zc, 2.0, false);
    if has_zram {
        draw_pulse_on_path(cr, t_zram, (state.phase + 0.5) % 1.0, p.c_zram, 3.0);
    }

    let t_swap = &[(188.0 + dx, 168.0), (188.0 + dx, 214.0)];
    let sc = if mb_has_swap {
        (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.36)
    } else {
        p.trace_idle
    };
    draw_polyline(cr, t_swap, sc, 2.0, true);
    if mb_has_swap {
        draw_pulse_on_path(cr, t_swap, (state.phase + 0.3) % 1.0, p.c_swap, 3.0);
    }

    // Side bay traces
    for (i, d) in side_drives.iter().enumerate() {
        let ty = if i == 0 { 118.0 } else { 244.0 };
        let path = &[(498.0, 186.0 + i as f64 * 10.0), (548.0, 186.0 + i as f64 * 10.0), (548.0, ty), (578.0, ty)];
        let col = if d.has_swap() {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.36)
        } else {
            p.trace_idle
        };
        draw_polyline(cr, path, col, 1.5, d.has_swap());
        if d.has_swap() {
            draw_pulse_on_path(cr, path, (state.phase + 0.65) % 1.0, p.c_swap, 2.8);
        }
    }

    // CPU Cooler Block
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    rounded_rect(cr, 134.0 + dx, 72.0, 108.0, 96.0, 14.0);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill_preserve();
    set_rgba(cr, if cpu_hovered { (p.c_app.0, p.c_app.1, p.c_app.2, 0.9) } else { p.chassis_stroke });
    cr.set_line_width(1.4);
    let _ = cr.stroke();
    cr.arc(188.0 + dx, 120.0, 30.0, 0.0, 2.0 * PI);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgb(cr, p.c_app);
    cr.set_line_width(1.4);
    let _ = cr.stroke();
    draw_text(area, cr, 188.0 + dx, 124.0, "CPU", 11.5, true, true, p.text_hi, 0.5);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 134.0 + dx,
        y: 72.0,
        w: 108.0,
        h: 96.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // 4 Vertical DIMM slots
    let pop_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_slot_used = bd.used / pop_count as u64;
    let per_slot_total = bd.total / pop_count as u64;
    for (idx, slot) in topo.slots.iter().take(4).enumerate() {
        let slot_x = 326.0 + dx + idx as f64 * 44.0;
        let id = format!("dimm-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let slot_total_bytes = if slot.size_gb > 0 {
            slot.size_gb as u64 * 1024 * 1024 * 1024
        } else {
            per_slot_total
        };
        let cap = if slot.populated {
            format_compact_pair(per_slot_used, slot_total_bytes).replace(" / ", "/")
        } else {
            String::new()
        };
        draw_dimm_v(area, cr, slot_x, 72.0, 34.0, 134.0, &cap, ram_segs, slot.populated, hovered, p);
        if slot.populated {
            zones.push(HitZone {
                id,
                x: slot_x,
                y: 72.0,
                w: 34.0,
                h: 152.0,
                tooltip: build_dimm_tooltip(slot, per_slot_used, slot_total_bytes, bd, topo.dmidecode_unlocked),
            });
        }
    }

    // Motherboard M.2 NVMe slot (dual bars: Swap + Disk)
    if let Some(drive) = mb_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 114.0 + dx, 214.0, 202.0, 82.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 114.0 + dx,
            y: 214.0,
            w: 202.0,
            h: 82.0,
            tooltip: build_drive_tooltip(drive),
        });
    }

    // PSU shroud
    rounded_rect(cr, cx + 30.0 + dx, cy + 302.0, 470.0, 30.0, 8.0);
    set_rgb(cr, p.c_bat);
    let _ = cr.fill_preserve();
    set_rgba(cr, p.slot_stroke);
    cr.set_line_width(1.0);
    let _ = cr.stroke();

    // Right-side Storage Bays (SATA SSD / 3.5" HDD / extra NVMe)
    for (idx, drive) in side_drives.iter().enumerate() {
        let id = format!("drive-{}", idx + 1);
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let (bx, by, bw, bh) = if idx == 0 {
            (578.0, 64.0, 246.0, 108.0)
        } else {
            (578.0, 186.0, 246.0, 120.0)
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
    for i in 0..16 {
        rounded_rect(cr, cx + cw - 10.0, cy + 36.0 + i as f64 * 18.0, 5.0, 11.0, 2.0);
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
    let (cx, cy, cw, ch) = (130.0, 14.0, 640.0, 352.0);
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
        let ty = 78.0 + i as f64 * 11.0;
        let col = if i % 2 == 0 {
            (p.c_app.0, p.c_app.1, p.c_app.2, 0.30)
        } else {
            (p.c_zram.0, p.c_zram.1, p.c_zram.2, 0.30)
        };
        draw_polyline(cr, &[(378.0, ty), (456.0, ty)], col, 1.8, false);
    }
    draw_pulse_on_path(cr, &[(378.0, 89.0), (456.0, 89.0)], state.phase, p.c_app, 3.0);
    if bd.zram_disk_size > 0 {
        draw_pulse_on_path(cr, &[(378.0, 144.0), (456.0, 144.0)], (state.phase + 0.45) % 1.0, p.c_zram, 3.0);
    }

    let primary_drive = topo.drives.first();
    let has_swap = primary_drive.is_some_and(|d| d.has_swap());
    let s_trace = &[(294.0, 198.0), (294.0, 248.0)];
    draw_polyline(
        cr,
        s_trace,
        if has_swap {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.36)
        } else {
            p.trace_idle
        },
        2.0,
        true,
    );
    if has_swap {
        draw_pulse_on_path(cr, s_trace, (state.phase + 0.6) % 1.0, p.c_swap, 3.0);
    }

    // SoC Die
    let cpu_hovered = state.hovered_id.as_deref() == Some("cpu");
    draw_cpu_block(area, cr, 210.0, 62.0, 168.0, 136.0, "SoC", cpu_hovered, p);
    zones.push(HitZone {
        id: "cpu".to_string(),
        x: 210.0,
        y: 62.0,
        w: 168.0,
        h: 136.0,
        tooltip: build_cpu_tooltip(topo),
    });

    // Two soldered LPDDR packages with exact used/total
    let pop_count = topo.slots.iter().filter(|s| s.populated).count().max(1);
    let per_used = bd.used / pop_count as u64;
    let per_total = bd.total / pop_count as u64;
    for (idx, slot) in topo.slots.iter().take(2).enumerate() {
        let sy = 64.0 + idx as f64 * 72.0;
        let id = format!("lpddr-{idx}");
        let hovered = state.hovered_id.as_deref() == Some(id.as_str());
        let st_bytes = if slot.size_gb > 0 {
            slot.size_gb as u64 * 1024 * 1024 * 1024
        } else {
            per_total
        };
        rounded_rect(cr, 456.0, sy, 232.0, 60.0, 8.0);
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
        cr.set_line_width(if hovered { 1.6 } else { 1.2 });
        let _ = cr.stroke();
        draw_text(area, cr, 470.0, sy + 20.0, "LPDDR", 10.5, true, true, p.text_hi, 0.0);
        draw_text(
            area,
            cr,
            674.0,
            sy + 20.0,
            &format_compact_pair(per_used, st_bytes),
            10.5,
            true,
            true,
            p.text_mid,
            1.0,
        );
        draw_seg_bar_h(cr, 470.0, sy + 29.0, 204.0, 19.0, ram_segs, p);
        zones.push(HitZone {
            id,
            x: 456.0,
            y: sy,
            w: 232.0,
            h: 60.0,
            tooltip: build_dimm_tooltip(slot, per_used, st_bytes, bd, topo.dmidecode_unlocked),
        });
    }

    // Storage drive with dual bars
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        draw_nvme_dual(area, cr, 210.0, 248.0, 478.0, 84.0, drive, hovered, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: 210.0,
            y: 248.0,
            w: 478.0,
            h: 84.0,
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
    let (cx, cy, cw, ch) = (110.0, 14.0, 680.0, 352.0);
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
        cx + 32.0,
        cy + 40.0,
        &topo.chassis_detail,
        11.0,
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
    cr.set_line_width(if ram_hovered { 1.6 } else { 1.2 });
    let _ = cr.stroke();

    let vram_title = format!("vRAM · {}", format_usage_pair(bd.used, bd.total));
    draw_text(area, cr, cx + 68.0, cy + 88.0, &vram_title, 12.5, true, true, p.text_hi, 0.0);
    if let Some(ratio) = bd.compression_ratio {
        draw_text(
            area,
            cr,
            cx + cw - 68.0,
            cy + 88.0,
            &format!("ZRAM {:.1}×", ratio),
            11.0,
            true,
            true,
            p.c_zram_fg,
            1.0,
        );
    }
    draw_seg_bar_h(cr, cx + 68.0, cy + 112.0, cw - 136.0, 32.0, ram_segs, p);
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
    let trace = &[(VIEW_W / 2.0, cy + 172.0), (VIEW_W / 2.0, cy + 224.0)];
    draw_polyline(
        cr,
        trace,
        if has_swap {
            (p.c_swap.0, p.c_swap.1, p.c_swap.2, 0.36)
        } else {
            p.trace_idle
        },
        2.0,
        true,
    );
    if has_swap {
        draw_pulse_on_path(cr, trace, state.phase, p.c_swap, 3.0);
    }

    // VirtIO Disk Card with Dual Bars (Swap + Disk)
    if let Some(drive) = primary_drive {
        let hovered = state.hovered_id.as_deref() == Some("drive-0");
        rounded_rect(cr, cx + 48.0, cy + 224.0, cw - 96.0, 96.0, 12.0);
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
            cx + 68.0,
            cy + 247.0,
            drive.media_short_label(),
            11.5,
            true,
            true,
            p.text_hi,
            0.0,
        );
        draw_dual_drive_bars(area, cr, cx + 68.0, cy + 266.0, cw - 136.0, drive, p);
        zones.push(HitZone {
            id: "drive-0".to_string(),
            x: cx + 48.0,
            y: cy + 224.0,
            w: cw - 96.0,
            h: 96.0,
            tooltip: build_drive_tooltip(drive),
        });
    }
}

// ─── Reusable Vector Primitives ─────────────────────────────────────────────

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
    draw_text(area, cr, x, y, &swap_lbl, 9.0, true, false, p.text_dim, 0.0);
    draw_text(
        area,
        cr,
        x + w,
        y,
        &swap_val,
        9.5,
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
    draw_seg_bar_h(cr, x, y + 4.5, w, 7.5, &swap_segs, p);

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
    draw_text(area, cr, x, y + 25.0, &disk_lbl, 9.0, true, false, p.text_dim, 0.0);
    draw_text(area, cr, x + w, y + 25.0, &disk_val, 9.5, true, true, p.c_disk_fg, 1.0);
    let disk_segs = if disk_frac > 0.0 {
        vec![(disk_frac, p.c_disk)]
    } else {
        vec![]
    };
    draw_seg_bar_h(cr, x, y + 29.5, w, 7.5, &disk_segs, p);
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
        rounded_rect(cr, x - 3.0, y - 3.0, w + 6.0, h + 6.0, 9.0);
        cr.set_source_rgba(p.c_swap.0, p.c_swap.1, p.c_swap.2, if hovered { 0.24 } else { 0.14 });
        let _ = cr.fill();
    }
    rounded_rect(cr, x, y, w, h, 7.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if active || hovered {
        set_rgb(cr, p.c_swap);
        cr.set_line_width(if hovered { 1.8 } else { 1.4 });
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.2);
    }
    let _ = cr.stroke();

    // M.2 gold edge pins
    let mut py = y + 10.0;
    while py < y + h - 10.0 {
        rounded_rect(cr, x, py, 5.0, 2.5, 0.6);
        cr.set_source_rgba(p.gold.0, p.gold.1, p.gold.2, 0.85);
        let _ = cr.fill();
        py += 5.6;
    }
    draw_screw(cr, x + w - 9.0, y + h / 2.0, 3.0, p);

    draw_text(
        area,
        cr,
        x + 14.0,
        y + 19.0,
        drive.media_short_label(),
        11.0,
        true,
        true,
        p.text_hi,
        0.0,
    );
    draw_dual_drive_bars(area, cr, x + 14.0, y + 36.0, w - 34.0, drive, p);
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
    rounded_rect(cr, x, y, w, h, 10.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if drive.has_swap() || hovered {
        set_rgb(cr, if drive.has_swap() { p.c_swap } else { p.c_app });
        cr.set_line_width(1.5);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.1);
    }
    let _ = cr.stroke();

    match drive.media {
        DriveMedia::Hdd => {
            let (px, py) = (x + 44.0, y + h / 2.0);
            cr.arc(px, py, 30.0, 0.0, 2.0 * PI);
            set_rgb(cr, p.chassis_inner);
            let _ = cr.fill_preserve();
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(1.3);
            let _ = cr.stroke();

            // Rotating metallic specular arcs
            let a0 = phase * 2.0 * PI;
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.34);
            cr.set_line_width(1.8);
            cr.arc(px, py, 25.0, a0, a0 + 1.05);
            let _ = cr.stroke();
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.20);
            cr.arc(px, py, 25.0, a0 + PI, a0 + PI + 0.9);
            let _ = cr.stroke();

            cr.arc(px, py, 8.5, 0.0, 2.0 * PI);
            set_rgb(cr, p.metal_lo);
            let _ = cr.fill_preserve();
            set_rgba(cr, p.slot_stroke);
            cr.set_line_width(1.0);
            let _ = cr.stroke();

            // Actuator arm
            cr.move_to(px + 22.0, py + 30.0);
            cr.line_to(px + 9.0, py + 9.0);
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(2.8);
            cr.set_line_cap(gtk::cairo::LineCap::Round);
            let _ = cr.stroke();
        }
        _ => {
            rounded_rect(cr, x + 16.0, y + (h - 50.0) / 2.0, 40.0, 50.0, 6.0);
            set_rgb(cr, p.chassis_inner);
            let _ = cr.fill_preserve();
            set_rgba(cr, p.slot_stroke);
            cr.set_line_width(1.0);
            let _ = cr.stroke();
            set_rgb(cr, p.metal_hi);
            cr.set_line_width(2.0);
            let top = y + (h - 50.0) / 2.0;
            for &(dy, len) in &[(14.0, 24.0), (25.0, 18.0), (36.0, 22.0)] {
                cr.move_to(x + 24.0, top + dy);
                cr.line_to(x + 24.0 + len, top + dy);
            }
            let _ = cr.stroke();
        }
    }

    let text_x = if drive.media == DriveMedia::Hdd {
        x + 88.0
    } else {
        x + 68.0
    };
    let bar_w = (x + w - 14.0) - text_x;
    draw_text(
        area,
        cr,
        text_x,
        y + 22.0,
        drive.media_short_label(),
        11.0,
        true,
        true,
        p.text_hi,
        0.0,
    );
    draw_dual_drive_bars(area, cr, text_x, y + 42.0, bar_w, drive, p);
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

    rounded_rect(cr, x, y, w, h, 6.0);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.6);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.2);
    }
    let _ = cr.stroke();

    // Retention clips
    set_rgb(cr, p.metal_hi);
    cr.set_line_width(2.0);
    cr.move_to(x - 5.0, y + 9.0);
    cr.line_to(x, y + 9.0);
    cr.line_to(x, y + h - 9.0);
    cr.line_to(x - 5.0, y + h - 9.0);
    cr.move_to(x + w + 5.0, y + 9.0);
    cr.line_to(x + w, y + 9.0);
    cr.line_to(x + w, y + h - 9.0);
    cr.line_to(x + w + 5.0, y + h - 9.0);
    let _ = cr.stroke();

    // Gold edge pins with key notch
    let mut px = x + 16.0;
    while px < x + w - 16.0 {
        if (px - (x + w * 0.42)).abs() > 6.0 {
            rounded_rect(cr, px, y + h - 5.0, 3.2, 5.0, 0.8);
            cr.set_source_rgba(p.gold.0, p.gold.1, p.gold.2, 0.82);
            let _ = cr.fill();
        }
        px += 6.2;
    }

    draw_text(area, cr, x + 12.0, y + 16.0, "RAM", 10.0, true, true, p.text_mid, 0.0);
    draw_text(area, cr, x + w - 12.0, y + 16.0, cap, 10.5, true, true, p.text_hi, 1.0);
    draw_seg_bar_h(cr, x + 12.0, y + 24.0, w - 24.0, h - 34.0, segs, p);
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
    segs: &[(f64, (f64, f64, f64))],
    populated: bool,
    hovered: bool,
    p: &Palette,
) {
    if !populated {
        rounded_rect(cr, x, y, w, h, 4.0);
        set_rgb(cr, p.slot_empty);
        let _ = cr.fill_preserve();
        set_rgba(cr, p.slot_stroke);
        cr.set_dash(&[4.0, 3.0], 0.0);
        cr.set_line_width(1.1);
        let _ = cr.stroke();
        cr.set_dash(&[], 0.0);
        rounded_rect(cr, x + 3.0, y - 5.0, w - 6.0, 5.0, 1.5);
        set_rgb(cr, p.metal_lo);
        let _ = cr.fill();
        rounded_rect(cr, x + 3.0, y + h, w - 6.0, 5.0, 1.5);
        let _ = cr.fill();
        return;
    }

    rounded_rect(cr, x - 2.0, y - 2.0, w + 4.0, h + 4.0, 6.0);
    cr.set_source_rgba(p.c_app.0, p.c_app.1, p.c_app.2, if hovered { 0.24 } else { 0.11 });
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 4.5);
    set_rgb(cr, p.module_bg);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.6);
    } else {
        set_rgba(cr, p.module_stroke);
        cr.set_line_width(1.3);
    }
    let _ = cr.stroke();

    rounded_rect(cr, x + 3.0, y - 5.0, w - 6.0, 5.0, 1.5);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill();
    rounded_rect(cr, x + 3.0, y + h, w - 6.0, 5.0, 1.5);
    let _ = cr.fill();

    draw_seg_bar_v(cr, x + 5.0, y + 8.0, w - 10.0, h - 16.0, segs, p);
    draw_text(area, cr, x + w / 2.0, y + h + 18.0, cap, 9.2, true, true, p.text_mid, 0.5);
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
    rounded_rect(cr, x, y, w, h, 4.0);
    set_rgba(cr, p.c_free);
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 4.0);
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
                cr.set_line_width(1.3);
                cr.move_to(cur, y);
                cr.line_to(cur, y + h);
                let _ = cr.stroke();
            }
            cur += sw;
        }
    }
    // Top subtle glass sheen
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
    rounded_rect(cr, x, y, w, h, 4.0);
    set_rgba(cr, p.c_free);
    let _ = cr.fill();

    rounded_rect(cr, x, y, w, h, 4.0);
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
                cr.set_line_width(1.3);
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
    rounded_rect(cr, x, y, w, h, 11.0);
    set_rgb(cr, p.metal_hi);
    let _ = cr.fill_preserve();
    if hovered {
        set_rgb(cr, p.c_app);
        cr.set_line_width(1.7);
    } else {
        set_rgba(cr, p.chassis_stroke);
        cr.set_line_width(1.3);
    }
    let _ = cr.stroke();

    let pad_x = w * 0.16;
    let pad_y = h * 0.20;
    rounded_rect(cr, x + pad_x, y + pad_y, w - pad_x * 2.0, h - pad_y * 2.0, 6.0);
    set_rgb(cr, p.chassis_inner);
    let _ = cr.fill_preserve();
    set_rgb(cr, p.c_app);
    cr.set_line_width(1.1);
    let _ = cr.stroke();

    draw_text(area, cr, x + w / 2.0, y + h / 2.0 + 4.0, label, 12.0, true, true, p.text_hi, 0.5);
    for &(sx, sy) in &[
        (x + 9.0, y + 9.0),
        (x + w - 9.0, y + 9.0),
        (x + 9.0, y + h - 9.0),
        (x + w - 9.0, y + h - 9.0),
    ] {
        draw_screw(cr, sx, sy, 2.2, p);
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

    // Subtle darker center shade for metallic depth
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

    // Soft outer halo + crisp luminous dot
    cr.set_source_rgba(color.0, color.1, color.2, 0.22);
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
    if bd.zram_in_ram > 0 {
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
    if bd.zram_in_ram > 0 {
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
