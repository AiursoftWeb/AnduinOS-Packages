use std::fs;

use super::exec;
use crate::config;
use crate::i18n::{i18n, i18n_fmt};

/// Read a sysctl value from /proc/sys.
pub fn read_sysctl_live(key: &str) -> Result<String, String> {
    let path = sysctl_proc_path(key);
    fs::read_to_string(&path)
        .map(|s| s.trim().to_string())
        .map_err(|e| i18n_fmt(&i18n("Cannot read {0}: {1}"), &[&path, &e.to_string()]))
}

/// Get the current swappiness value from /proc/sys/vm/swappiness.
pub fn read_swappiness() -> Result<u8, String> {
    let val = read_sysctl_live("vm.swappiness")?;
    val.parse::<u8>()
        .map_err(|e| i18n_fmt(&i18n("Cannot parse swappiness: {0}"), &[&e.to_string()]))
}

/// Get the recommended swappiness value based on system configuration.
/// If zram is active: 100 — prefer fast LZ4-compressed RAM swap over dropping
/// file cache (decompression is nanoseconds vs milliseconds for disk reads).
/// Otherwise uses a RAM-based heuristic (lower swappiness for large-RAM desktops).
pub fn recommended_swappiness() -> u8 {
    let has_zram = !super::zram::read_zram_devices().is_empty();
    if has_zram {
        return 100;
    }

    let total_ram = read_total_ram().unwrap_or(32 * 1024 * 1024 * 1024);
    let ram_gb = total_ram as f64 / (1024.0 * 1024.0 * 1024.0);
    if ram_gb >= 16.0 {
        10
    } else if ram_gb >= 8.0 {
        30
    } else {
        60
    }
}

/// Get total RAM from /proc/meminfo (in bytes).
pub fn read_total_ram() -> Result<u64, String> {
    let content = fs::read_to_string(config::PROC_MEMINFO)
        .map_err(|e| i18n_fmt(&i18n("Cannot read /proc/meminfo: {0}"), &[&e.to_string()]))?;

    for line in content.lines() {
        if line.starts_with("MemTotal:") {
            let parts: Vec<&str> = line.split_whitespace().collect();
            if parts.len() >= 2 {
                return parts[1]
                    .parse::<u64>()
                    .map(|kb| kb * 1024)
                    .map_err(|e| i18n_fmt(&i18n("Cannot parse MemTotal: {0}"), &[&e.to_string()]));
            }
        }
    }
    Err(i18n("MemTotal not found"))
}

// ─── Internal helpers ────────────────────────────────────────────────────────

/// Convert a dotted sysctl key to its /proc/sys path.
/// "vm.swappiness" → "/proc/sys/vm/swappiness"
fn sysctl_proc_path(key: &str) -> String {
    format!("/proc/sys/{}", key.replace('.', "/"))
}

// ─── Write operations (require pkexec) ─────────────────────────────────────

/// Persist vm.swappiness to /etc/sysctl.d/90-anduinos-swapcontrol.conf via
/// the structured Polkit helper (never raw tee).
pub fn write_swappiness_conf(value: u8) -> Result<String, String> {
    exec::run_helper("write-swappiness", &[&value.to_string()])
}

/// Apply a single sysctl value immediately.
pub fn apply_live(key: &str, value: &str) -> Result<String, String> {
    exec::run_helper("sysctl", &["-w", &format!("{key}={value}")])
}

/// Set vm.swappiness both immediately and in our config file.
pub fn set_swappiness(value: u8) -> Result<String, String> {
    let val_str = value.to_string();
    // Apply immediately
    let immediate = apply_live("vm.swappiness", &val_str);
    // Persist in config file
    let persisted = write_swappiness_conf(value);

    // Surface ANY failure — never silently drop persistence or live errors.
    match (immediate, persisted) {
        (Err(e1), Err(e2)) => Err(i18n_fmt(
            &i18n("Failed to set swappiness: {0} / {1}"),
            &[&e1, &e2],
        )),
        (Err(e), Ok(_)) | (Ok(_), Err(e)) => Err(i18n_fmt(
            &i18n("Failed to set swappiness: {0}"),
            &[&e],
        )),
        (Ok(_), Ok(_)) => Ok(i18n("swappiness updated")),
    }
}
