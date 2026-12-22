//! Zero-root hardware topology, dual-bar drive metrics (Swap + Disk), and sensors.
//!
//! All probes read world-readable `/sys` and `/proc` files plus GIO `statvfs`
//! filesystem info so the app starts cleanly with ZERO Polkit / `pkexec` prompts.

use gtk::gio;
use gtk::prelude::FileExt;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use crate::swap::ram_info::RamInfo;
use crate::swap::types::{SwapDeviceKind, SwapInventory};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ChassisKind {
    Laptop,
    Desktop,
    SoC,
    VirtualMachine,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DriveMedia {
    Nvme,
    SataSsd,
    Hdd,
    VirtIo,
    Emmc,
}

#[derive(Debug, Clone)]
pub struct BatteryTelemetry {
    pub percent: u8,
    pub status: String,
    pub power_watts: Option<f64>,
    pub health_percent: Option<u8>,
    pub cycles: Option<u32>,
}

#[derive(Debug, Clone)]
pub struct DriveTopology {
    pub block_name: String, // e.g. "nvme0n1", "sda", "vda"
    pub media: DriveMedia,
    pub model: String,
    pub raw_capacity_bytes: u64,
    pub swap_used_bytes: u64,
    pub swap_total_bytes: u64,
    pub swap_paths: Vec<String>,
    pub disk_used_bytes: u64,
    pub disk_total_bytes: u64,
    pub mount_points: Vec<String>,
}

impl DriveTopology {
    pub fn has_swap(&self) -> bool {
        self.swap_total_bytes > 0
    }

    pub fn media_short_label(&self) -> &'static str {
        match self.media {
            DriveMedia::Nvme => "NVMe",
            DriveMedia::SataSsd => "SATA SSD",
            DriveMedia::Hdd => "3.5\" HDD",
            DriveMedia::VirtIo => "VirtIO Disk",
            DriveMedia::Emmc => "eMMC",
        }
    }
}

#[derive(Debug, Clone)]
pub struct DimmSlotVisual {
    pub locator: String,
    pub populated: bool,
    pub size_gb: u32,
    pub speed_mts: u32,
    pub manufacturer: String,
    pub part_number: String,
    pub ram_type: String,
}

#[derive(Debug, Clone)]
pub struct HardwareTopology {
    pub chassis: ChassisKind,
    pub chassis_detail: String,
    pub cpu_model: String,
    pub cpu_threads: usize,
    pub cpu_temp_c: Option<f64>,
    pub fan_rpms: Vec<u32>,
    pub battery: Option<BatteryTelemetry>,
    pub drives: Vec<DriveTopology>,
    pub slots: Vec<DimmSlotVisual>,
    pub dmidecode_unlocked: bool,
}

/// Probe hardware topology with zero elevated privileges.
pub fn probe_topology(
    total_ram_bytes: u64,
    swap_inv: &SwapInventory,
    dmi_ram: Option<&RamInfo>,
) -> HardwareTopology {
    let battery = read_battery();
    let (chassis, chassis_detail) = detect_chassis(battery.is_some(), dmi_ram);
    let (cpu_model, cpu_threads) = read_cpu_info();
    let cpu_temp_c = read_cpu_temp();
    let fan_rpms = read_fan_rpms();
    let drives = probe_drives(swap_inv);
    let dmidecode_unlocked = dmi_ram.is_some_and(|r| !r.dimms.is_empty());
    let slots = build_visual_slots(chassis, total_ram_bytes, dmi_ram);

    HardwareTopology {
        chassis,
        chassis_detail,
        cpu_model,
        cpu_threads,
        cpu_temp_c,
        fan_rpms,
        battery,
        drives,
        slots,
        dmidecode_unlocked,
    }
}

fn read_trimmed(path: impl AsRef<Path>) -> Option<String> {
    fs::read_to_string(path)
        .ok()
        .map(|s| s.trim().trim_end_matches('\0').trim().to_string())
        .filter(|s| !s.is_empty())
}

fn detect_chassis(has_battery: bool, dmi_ram: Option<&RamInfo>) -> (ChassisKind, String) {
    let sys_vendor = read_trimmed("/sys/class/dmi/id/sys_vendor").unwrap_or_default();
    let product_name = read_trimmed("/sys/class/dmi/id/product_name").unwrap_or_default();
    let chassis_type_num = read_trimmed("/sys/class/dmi/id/chassis_type")
        .and_then(|s| s.parse::<u32>().ok());
    let dt_model = read_trimmed("/proc/device-tree/model");
    let cpuinfo = fs::read_to_string("/proc/cpuinfo").unwrap_or_default();

    classify_chassis(
        &sys_vendor,
        &product_name,
        chassis_type_num,
        dt_model.as_deref(),
        &cpuinfo,
        has_battery,
        dmi_ram,
    )
}

pub fn classify_chassis(
    sys_vendor: &str,
    product_name: &str,
    chassis_type_num: Option<u32>,
    dt_model: Option<&str>,
    cpuinfo: &str,
    has_battery: bool,
    dmi_ram: Option<&RamInfo>,
) -> (ChassisKind, String) {
    let combined = format!("{sys_vendor} {product_name}").to_ascii_lowercase();
    let vm_markers = [
        "qemu",
        "kvm",
        "vmware",
        "virtualbox",
        "innotek",
        "xen",
        "bochs",
        "parallels",
        "virtual machine",
        "hyper-v",
        "standard pc",
    ];
    let has_hypervisor_flag = cpuinfo.lines().any(|l| {
        l.starts_with("flags")
            && l.split_whitespace().any(|tok| tok == "hypervisor")
    });
    if vm_markers.iter().any(|m| combined.contains(m))
        || (has_hypervisor_flag && !has_battery && chassis_type_num.is_none_or(|t| t <= 2))
    {
        let label = if !product_name.is_empty() {
            product_name.to_string()
        } else if !sys_vendor.is_empty() {
            sys_vendor.to_string()
        } else {
            "KVM / QEMU".to_string()
        };
        return (ChassisKind::VirtualMachine, label);
    }

    // SoC / soldered unified memory detection
    let soldered_dmi = dmi_ram.is_some_and(|r| {
        !r.dimms.is_empty()
            && r.dimms.iter().all(|d| {
                let ff = d.form_factor.to_ascii_lowercase();
                ff.contains("row of chips") || ff.contains("die") || r.ram_type.contains("LPDDR")
            })
    });
    if let Some(model) = dt_model {
        return (ChassisKind::SoC, model.to_string());
    }
    if soldered_dmi && !has_battery {
        let detail = if !product_name.is_empty() {
            product_name.to_string()
        } else {
            "Unified SoC".to_string()
        };
        return (ChassisKind::SoC, detail);
    }

    // Laptop chassis types per SMBIOS specification
    let is_laptop_dmi = matches!(
        chassis_type_num,
        Some(8 | 9 | 10 | 11 | 14 | 30 | 31 | 32)
    );
    if is_laptop_dmi || has_battery {
        let detail = if !product_name.is_empty() {
            product_name.to_string()
        } else {
            "Laptop".to_string()
        };
        return (ChassisKind::Laptop, detail);
    }

    let detail = if !product_name.is_empty() && product_name != "System Product Name" {
        product_name.to_string()
    } else if !sys_vendor.is_empty() && sys_vendor != "System manufacturer" {
        sys_vendor.to_string()
    } else {
        "Desktop".to_string()
    };
    (ChassisKind::Desktop, detail)
}

fn read_cpu_info() -> (String, usize) {
    let content = fs::read_to_string("/proc/cpuinfo").unwrap_or_default();
    let mut model = String::new();
    let mut threads = 0usize;
    for line in content.lines() {
        if line.starts_with("processor") {
            threads += 1;
        } else if model.is_empty() && (line.starts_with("model name") || line.starts_with("Hardware")) {
            if let Some((_, val)) = line.split_once(':') {
                model = val.trim().to_string();
            }
        }
    }
    if model.is_empty() {
        if let Some(dt) = read_trimmed("/proc/device-tree/model") {
            model = dt;
        } else {
            model = std::env::consts::ARCH.to_string();
        }
    }
    (model, threads.max(1))
}

fn read_cpu_temp() -> Option<f64> {
    let hwmon_dir = Path::new("/sys/class/hwmon");
    let preferred = [
        "coretemp",
        "k10temp",
        "zenpower",
        "cpu_thermal",
        "soc_thermal",
        "x86_pkg_temp",
        "acpitz",
    ];
    let mut best: Option<(usize, f64)> = None;
    for entry in fs::read_dir(hwmon_dir).ok()?.flatten() {
        let base = entry.path();
        let name = read_trimmed(base.join("name")).unwrap_or_default();
        let rank = preferred
            .iter()
            .position(|p| name.eq_ignore_ascii_case(p))
            .unwrap_or(99);
        if rank == 99 {
            continue;
        }
        if let Some(raw) = read_trimmed(base.join("temp1_input")).and_then(|s| s.parse::<f64>().ok())
        {
            let celsius = raw / 1000.0;
            if (5.0..125.0).contains(&celsius)
                && best.is_none_or(|(best_rank, _)| rank < best_rank)
            {
                best = Some((rank, celsius));
            }
        }
    }
    best.map(|(_, c)| c)
}

fn read_fan_rpms() -> Vec<u32> {
    let mut rpms = Vec::new();
    let Ok(entries) = fs::read_dir("/sys/class/hwmon") else {
        return rpms;
    };
    for entry in entries.flatten() {
        let base = entry.path();
        for idx in 1..=6 {
            let p = base.join(format!("fan{idx}_input"));
            if let Some(rpm) = read_trimmed(&p).and_then(|s| s.parse::<u32>().ok()) {
                if rpm > 0 && rpm < 20_000 {
                    rpms.push(rpm);
                }
            }
        }
    }
    rpms.truncate(2);
    rpms
}

fn read_battery() -> Option<BatteryTelemetry> {
    let entries = fs::read_dir("/sys/class/power_supply").ok()?;
    for entry in entries.flatten() {
        let base = entry.path();
        let kind = read_trimmed(base.join("type")).unwrap_or_default();
        if !kind.eq_ignore_ascii_case("Battery") {
            continue;
        }
        // Skip peripheral batteries (mouse/keyboard/HID)
        let scope = read_trimmed(base.join("scope")).unwrap_or_default();
        if scope.eq_ignore_ascii_case("Device") {
            continue;
        }
        let capacity = read_trimmed(base.join("capacity"))
            .and_then(|s| s.parse::<u8>().ok())?;
        let status = read_trimmed(base.join("status")).unwrap_or_else(|| "Unknown".to_string());

        let power_watts = read_trimmed(base.join("power_now"))
            .and_then(|s| s.parse::<f64>().ok())
            .map(|uw| uw / 1_000_000.0)
            .or_else(|| {
                let ua = read_trimmed(base.join("current_now"))?.parse::<f64>().ok()?;
                let uv = read_trimmed(base.join("voltage_now"))?.parse::<f64>().ok()?;
                Some((ua * uv) / 1_000_000_000_000.0)
            })
            .filter(|w| *w >= 0.0 && *w < 400.0);

        let health_percent = {
            let full = read_trimmed(base.join("energy_full"))
                .or_else(|| read_trimmed(base.join("charge_full")))
                .and_then(|s| s.parse::<f64>().ok());
            let design = read_trimmed(base.join("energy_full_design"))
                .or_else(|| read_trimmed(base.join("charge_full_design")))
                .and_then(|s| s.parse::<f64>().ok());
            match (full, design) {
                (Some(f), Some(d)) if d > 0.0 => {
                    Some(((f / d) * 100.0).round().clamp(1.0, 100.0) as u8)
                }
                _ => None,
            }
        };

        let cycles = read_trimmed(base.join("cycle_count"))
            .and_then(|s| s.parse::<u32>().ok())
            .filter(|&c| c > 0);

        return Some(BatteryTelemetry {
            percent: capacity.min(100),
            status,
            power_watts,
            health_percent,
            cycles,
        });
    }
    None
}

/// Normalize a Linux block device path (e.g. `/dev/nvme0n1p3`, `/dev/sda2`, `/dev/vda1`)
/// to its physical parent disk name (`nvme0n1`, `sda`, `vda`).
pub fn resolve_base_block_device(dev_path: &str) -> Option<String> {
    let canonical = fs::canonicalize(dev_path)
        .unwrap_or_else(|_| PathBuf::from(dev_path));
    let name = canonical.file_name()?.to_str()?;

    // Follow dm-crypt / LVM / LUKS device-mapper slaves recursively
    if name.starts_with("dm-") {
        if let Ok(slaves) = fs::read_dir(format!("/sys/block/{name}/slaves")) {
            for slave in slaves.flatten() {
                let sname = slave.file_name().to_string_lossy().to_string();
                if let Some(parent) = resolve_base_block_device(&format!("/dev/{sname}")) {
                    return Some(parent);
                }
            }
        }
    }

    strip_partition_suffix(name)
}

/// Pure helper to strip partition suffixes from block device names.
pub fn strip_partition_suffix(name: &str) -> Option<String> {
    if name.is_empty()
        || name.starts_with("loop")
        || name.starts_with("zram")
        || name.starts_with("ram")
        || name.starts_with("sr")
    {
        return None;
    }
    // nvme0n1p3 -> nvme0n1, mmcblk0p2 -> mmcblk0
    if name.starts_with("nvme") || name.starts_with("mmcblk") {
        if let Some(idx) = name.rfind('p') {
            if idx > 0 && name[idx + 1..].chars().all(|c| c.is_ascii_digit()) && !name[idx + 1..].is_empty() {
                return Some(name[..idx].to_string());
            }
        }
        return Some(name.to_string());
    }
    // sda2 -> sda, vda3 -> vda, xvda1 -> xvda
    let trimmed = name.trim_end_matches(|c: char| c.is_ascii_digit());
    if !trimmed.is_empty() {
        Some(trimmed.to_string())
    } else {
        None
    }
}

#[derive(Debug, Clone)]
struct MountEntry {
    source: String,
    mount_point: String,
}

fn read_proc_mounts() -> Vec<MountEntry> {
    let Ok(content) = fs::read_to_string("/proc/mounts") else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for line in content.lines() {
        let mut parts = line.split_whitespace();
        let Some(src) = parts.next() else { continue };
        let Some(mp_raw) = parts.next() else { continue };
        if !src.starts_with("/dev/") {
            continue;
        }
        let mount_point = mp_raw.replace("\\040", " ");
        out.push(MountEntry {
            source: src.to_string(),
            mount_point,
        });
    }
    out
}

fn find_mount_source_for_file(file_path: &str, mounts: &[MountEntry]) -> Option<String> {
    let mut best: Option<&MountEntry> = None;
    for m in mounts {
        let matches = if m.mount_point == "/" {
            file_path.starts_with('/')
        } else {
            file_path == m.mount_point
                || file_path
                    .strip_prefix(&m.mount_point)
                    .is_some_and(|rest| rest.starts_with('/'))
        };
        if matches && best.is_none_or(|b| m.mount_point.len() > b.mount_point.len()) {
            best = Some(m);
        }
    }
    best.map(|m| m.source.clone())
}

fn query_fs_usage(mount_point: &str) -> Option<(u64, u64)> {
    let file = gio::File::for_path(mount_point);
    let info = file
        .query_filesystem_info(
            "filesystem::size,filesystem::free,filesystem::used",
            gio::Cancellable::NONE,
        )
        .ok()?;
    let size = info.attribute_uint64("filesystem::size");
    if size == 0 {
        return None;
    }
    let used = if info.has_attribute("filesystem::used") {
        info.attribute_uint64("filesystem::used").min(size)
    } else {
        size.saturating_sub(info.attribute_uint64("filesystem::free"))
    };
    Some((used, size))
}

fn probe_drives(swap_inv: &SwapInventory) -> Vec<DriveTopology> {
    let mut drives: HashMap<String, DriveTopology> = HashMap::new();

    if let Ok(entries) = fs::read_dir("/sys/block") {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if name.starts_with("loop")
                || name.starts_with("ram")
                || name.starts_with("zram")
                || name.starts_with("dm-")
                || name.starts_with("sr")
                || name.starts_with("fd")
                || name.starts_with("md")
            {
                continue;
            }
            let base = entry.path();
            let sectors = read_trimmed(base.join("size"))
                .and_then(|s| s.parse::<u64>().ok())
                .unwrap_or(0);
            let raw_capacity_bytes = sectors.saturating_mul(512);
            if raw_capacity_bytes == 0 {
                continue;
            }

            let rotational = read_trimmed(base.join("queue/rotational"))
                .and_then(|s| s.parse::<u8>().ok())
                .unwrap_or(0);
            let media = if name.starts_with("nvme") {
                DriveMedia::Nvme
            } else if name.starts_with("vd") || name.starts_with("xvd") {
                DriveMedia::VirtIo
            } else if name.starts_with("mmcblk") {
                DriveMedia::Emmc
            } else if rotational == 1 {
                DriveMedia::Hdd
            } else {
                DriveMedia::SataSsd
            };

            let model = read_trimmed(base.join("device/model"))
                .unwrap_or_else(|| name.clone());

            drives.insert(
                name.clone(),
                DriveTopology {
                    block_name: name,
                    media,
                    model,
                    raw_capacity_bytes,
                    swap_used_bytes: 0,
                    swap_total_bytes: 0,
                    swap_paths: Vec::new(),
                    disk_used_bytes: 0,
                    disk_total_bytes: 0,
                    mount_points: Vec::new(),
                },
            );
        }
    }

    let mounts = read_proc_mounts();

    // Map mounted filesystems to their backing physical drive, deduplicating by
    // canonical block source + st_dev so Btrfs subvolumes (@root, @home, @var/log)
    // are NEVER double-counted.
    let mut seen_fs: HashSet<(String, u64)> = HashSet::new();
    let mut seen_sources: HashSet<String> = HashSet::new();
    for m in &mounts {
        let Some(base_dev) = resolve_base_block_device(&m.source) else {
            continue;
        };
        let Some(drive) = drives.get_mut(&base_dev) else {
            continue;
        };
        let canon_src = fs::canonicalize(&m.source)
            .map(|p| p.to_string_lossy().to_string())
            .unwrap_or_else(|_| m.source.clone());
        let st_dev = fs::metadata(&m.mount_point)
            .map(|md| md.dev())
            .unwrap_or(0);

        if seen_sources.contains(&canon_src) || (st_dev != 0 && !seen_fs.insert((base_dev.clone(), st_dev))) {
            continue;
        }
        seen_sources.insert(canon_src);

        if let Some((used, total)) = query_fs_usage(&m.mount_point) {
            drive.disk_used_bytes = drive.disk_used_bytes.saturating_add(used);
            drive.disk_total_bytes = drive.disk_total_bytes.saturating_add(total);
            if !drive.mount_points.contains(&m.mount_point) {
                drive.mount_points.push(m.mount_point.clone());
            }
        }
    }

    // Map active disk-backed swap devices onto their exact host drive.
    // Track any active swap whose backing disk couldn't be resolved directly
    // (e.g. overlayfs / container / multi-device pool) so we attach it to the
    // primary mounted drive instead of dropping it silently.
    let mut unmapped_swap_used: u64 = 0;
    let mut unmapped_swap_total: u64 = 0;
    let mut unmapped_swap_paths: Vec<String> = Vec::new();
    for sw in &swap_inv.devices {
        if !sw.active {
            continue;
        }
        let base_opt = match sw.kind {
            SwapDeviceKind::File => find_mount_source_for_file(&sw.path, &mounts)
                .and_then(|src| resolve_base_block_device(&src)),
            _ => resolve_base_block_device(&sw.path),
        };
        if let Some(drive) = base_opt.and_then(|b| drives.get_mut(&b)) {
            drive.swap_used_bytes = drive.swap_used_bytes.saturating_add(sw.used_bytes);
            drive.swap_total_bytes = drive.swap_total_bytes.saturating_add(sw.size_bytes);
            drive.swap_paths.push(sw.path.clone());
        } else {
            unmapped_swap_used = unmapped_swap_used.saturating_add(sw.used_bytes);
            unmapped_swap_total = unmapped_swap_total.saturating_add(sw.size_bytes);
            unmapped_swap_paths.push(sw.path.clone());
        }
    }

    let mut list: Vec<DriveTopology> = drives.into_values().collect();
    list.sort_by(|a, b| {
        b.has_swap()
            .cmp(&a.has_swap())
            .then_with(|| (b.disk_total_bytes > 0).cmp(&(a.disk_total_bytes > 0)))
            .then_with(|| b.raw_capacity_bytes.cmp(&a.raw_capacity_bytes))
            .then_with(|| a.block_name.cmp(&b.block_name))
    });
    if unmapped_swap_total > 0 {
        if let Some(primary) = list.first_mut() {
            primary.swap_used_bytes = primary.swap_used_bytes.saturating_add(unmapped_swap_used);
            primary.swap_total_bytes = primary.swap_total_bytes.saturating_add(unmapped_swap_total);
            primary.swap_paths.extend(unmapped_swap_paths);
        }
    }
    list
}

fn build_visual_slots(
    chassis: ChassisKind,
    total_ram_bytes: u64,
    dmi_ram: Option<&RamInfo>,
) -> Vec<DimmSlotVisual> {
    if let Some(ram) = dmi_ram {
        if !ram.dimms.is_empty() {
            let mut out: Vec<DimmSlotVisual> = ram
                .dimms
                .iter()
                .enumerate()
                .map(|(i, d)| DimmSlotVisual {
                    locator: if d.locator.is_empty() {
                        format!("DIMM {}", i + 1)
                    } else {
                        d.locator.clone()
                    },
                    populated: d.size_gb > 0,
                    size_gb: d.size_gb,
                    speed_mts: d.speed_mts.max(ram.speed_mts),
                    manufacturer: if d.manufacturer.is_empty() {
                        ram.manufacturer.clone()
                    } else {
                        d.manufacturer.clone()
                    },
                    part_number: d.part_number.clone(),
                    ram_type: ram.ram_type.clone(),
                })
                .collect();
            if chassis == ChassisKind::Desktop && out.len() < 4 {
                while out.len() < 4 {
                    out.push(DimmSlotVisual {
                        locator: format!("DIMM {}", out.len() + 1),
                        populated: false,
                        size_gb: 0,
                        speed_mts: 0,
                        manufacturer: String::new(),
                        part_number: String::new(),
                        ram_type: String::new(),
                    });
                }
            }
            return out;
        }
    }

    // Zero-root clean representation inferred from MemTotal + chassis
    let total_gib_rounded = ((total_ram_bytes as f64) / (1024.0 * 1024.0 * 1024.0))
        .ceil()
        .max(1.0) as u32;
    let nominal_gb = next_nominal_ram_gb(total_gib_rounded);

    match chassis {
        ChassisKind::VirtualMachine => vec![DimmSlotVisual {
            locator: "vRAM".to_string(),
            populated: true,
            size_gb: nominal_gb,
            speed_mts: 0,
            manufacturer: String::new(),
            part_number: String::new(),
            ram_type: "Virtual".to_string(),
        }],
        ChassisKind::SoC => {
            let half = (nominal_gb / 2).max(1);
            vec![
                DimmSlotVisual {
                    locator: "LPDDR CH0".to_string(),
                    populated: true,
                    size_gb: half,
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: "LPDDR".to_string(),
                },
                DimmSlotVisual {
                    locator: "LPDDR CH1".to_string(),
                    populated: true,
                    size_gb: nominal_gb.saturating_sub(half).max(1),
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: "LPDDR".to_string(),
                },
            ]
        }
        ChassisKind::Laptop => {
            if nominal_gb >= 16 {
                let half = nominal_gb / 2;
                vec![
                    DimmSlotVisual {
                        locator: "Channel A".to_string(),
                        populated: true,
                        size_gb: half,
                        speed_mts: 0,
                        manufacturer: String::new(),
                        part_number: String::new(),
                        ram_type: String::new(),
                    },
                    DimmSlotVisual {
                        locator: "Channel B".to_string(),
                        populated: true,
                        size_gb: nominal_gb - half,
                        speed_mts: 0,
                        manufacturer: String::new(),
                        part_number: String::new(),
                        ram_type: String::new(),
                    },
                ]
            } else {
                vec![DimmSlotVisual {
                    locator: "Channel A".to_string(),
                    populated: true,
                    size_gb: nominal_gb,
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: String::new(),
                }]
            }
        }
        ChassisKind::Desktop => {
            let half = (nominal_gb / 2).max(1);
            vec![
                DimmSlotVisual {
                    locator: "DIMM A1".to_string(),
                    populated: false,
                    size_gb: 0,
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: String::new(),
                },
                DimmSlotVisual {
                    locator: "DIMM A2".to_string(),
                    populated: true,
                    size_gb: half,
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: String::new(),
                },
                DimmSlotVisual {
                    locator: "DIMM B1".to_string(),
                    populated: false,
                    size_gb: 0,
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: String::new(),
                },
                DimmSlotVisual {
                    locator: "DIMM B2".to_string(),
                    populated: true,
                    size_gb: nominal_gb.saturating_sub(half).max(1),
                    speed_mts: 0,
                    manufacturer: String::new(),
                    part_number: String::new(),
                    ram_type: String::new(),
                },
            ]
        }
    }
}

fn next_nominal_ram_gb(gib: u32) -> u32 {
    for std_size in [2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 512] {
        if gib <= std_size {
            return std_size;
        }
    }
    gib
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_partition_suffixes_accurately() {
        assert_eq!(strip_partition_suffix("nvme0n1p3").as_deref(), Some("nvme0n1"));
        assert_eq!(strip_partition_suffix("nvme0n1").as_deref(), Some("nvme0n1"));
        assert_eq!(strip_partition_suffix("mmcblk0p2").as_deref(), Some("mmcblk0"));
        assert_eq!(strip_partition_suffix("sda2").as_deref(), Some("sda"));
        assert_eq!(strip_partition_suffix("vda3").as_deref(), Some("vda"));
        assert_eq!(strip_partition_suffix("loop0"), None);
        assert_eq!(strip_partition_suffix("zram0"), None);
    }

    #[test]
    fn classifies_chassis_correctly_without_root() {
        let (k, _) = classify_chassis("QEMU", "Standard PC (Q35)", None, None, "", false, None);
        assert_eq!(k, ChassisKind::VirtualMachine);

        let (k, _) = classify_chassis("LENOVO", "ThinkPad X1", Some(10), None, "", true, None);
        assert_eq!(k, ChassisKind::Laptop);

        let (k, _) = classify_chassis("ASUS", "ROG Strix", Some(3), None, "", false, None);
        assert_eq!(k, ChassisKind::Desktop);

        let (k, _) = classify_chassis("", "", None, Some("Raspberry Pi 5 Model B"), "", false, None);
        assert_eq!(k, ChassisKind::SoC);
    }
}
