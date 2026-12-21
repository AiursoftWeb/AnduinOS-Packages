//! Zero-root Top Memory Consumers probe via `/proc/<pid>/status`.
//!
//! Reads world-readable `Name`, `VmRSS`, and `VmSwap` across all processes,
//! aggregates helper processes by application name, and estimates physical RAM
//! occupied by ZRAM-compressed pages using live `/sys/block/zram*/mm_stat`.

use std::collections::HashMap;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConsumerSort {
    PhysicalRam,
    Swapped,
    Combined,
}

#[derive(Debug, Clone)]
pub struct AppMemoryConsumer {
    pub app_name: String,
    pub process_count: usize,
    pub rss_bytes: u64,
    pub swap_bytes: u64,
    /// Estimated physical RAM consumed inside ZRAM for the swapped portion.
    pub zram_in_ram_est_bytes: u64,
    /// Estimated bytes residing on Disk Swap (outside RAM).
    pub disk_swap_est_bytes: u64,
}

impl AppMemoryConsumer {
    pub fn total_footprint_bytes(&self) -> u64 {
        self.rss_bytes.saturating_add(self.swap_bytes)
    }
}

#[derive(Debug, Clone, Default)]
pub struct ProcessStatusSample {
    pub name: String,
    pub rss_bytes: u64,
    pub swap_bytes: u64,
}

/// Parse `/proc/<pid>/status` content into `ProcessStatusSample`.
pub fn parse_proc_status(content: &str) -> Option<ProcessStatusSample> {
    let mut name = String::new();
    let mut rss_kib: u64 = 0;
    let mut swap_kib: u64 = 0;
    let mut found_vm = false;

    for line in content.lines() {
        if let Some(rest) = line.strip_prefix("Name:") {
            name = rest.trim().to_string();
        } else if let Some(rest) = line.strip_prefix("VmRSS:") {
            rss_kib = parse_kib_field(rest);
            found_vm = true;
        } else if let Some(rest) = line.strip_prefix("VmSwap:") {
            swap_kib = parse_kib_field(rest);
            found_vm = true;
        }
    }

    if name.is_empty() || !found_vm || (rss_kib == 0 && swap_kib == 0) {
        return None;
    }

    Some(ProcessStatusSample {
        name,
        rss_bytes: rss_kib.saturating_mul(1024),
        swap_bytes: swap_kib.saturating_mul(1024),
    })
}

fn parse_kib_field(rest: &str) -> u64 {
    rest.split_whitespace()
        .next()
        .and_then(|n| n.parse::<u64>().ok())
        .unwrap_or(0)
}

/// Normalize executable/comm names so multi-process apps (browsers, Electron, compilers)
/// group into clean readable rows.
fn resolve_group_name(proc_dir: &Path, status_name: &str) -> String {
    // Try cmdline argv[0] basename first when status_name is a generic worker thread name
    let generic = matches!(
        status_name,
        "MainThread"
            | "Web Content"
            | "Isolated Web Co"
            | "WebExtensions"
            | "Privileged Cont"
            | "RDD Process"
            | "Utility Process"
            | "Socket Process"
            | "chrome"
            | "chromium"
            | "electron"
    );
    if generic {
        if let Ok(raw) = fs::read(proc_dir.join("cmdline")) {
            if let Some(first) = raw.split(|&b| b == 0).next() {
                if let Ok(arg0) = std::str::from_utf8(first) {
                    let base = Path::new(arg0)
                        .file_name()
                        .and_then(|s| s.to_str())
                        .unwrap_or("")
                        .trim();
                    if !base.is_empty() && !base.starts_with('-') {
                        let cleaned = base.trim_end_matches("-bin");
                        if !cleaned.is_empty() {
                            return cleaned.to_string();
                        }
                    }
                }
            }
        }
    }
    status_name.to_string()
}

/// Read all visible processes from `/proc`, aggregate by app name, and compute
/// ZRAM vs Disk Swap attribution using live system swap/zram stats.
pub fn read_top_consumers(
    zram_used_bytes: u64,
    zram_mem_used_total: u64,
    zram_orig_data_size: u64,
    disk_swap_used_bytes: u64,
) -> Vec<AppMemoryConsumer> {
    let mut samples = Vec::new();
    let Ok(entries) = fs::read_dir("/proc") else {
        return Vec::new();
    };

    for entry in entries.flatten() {
        let fname = entry.file_name();
        let Some(pid_str) = fname.to_str() else {
            continue;
        };
        if !pid_str.chars().all(|c| c.is_ascii_digit()) {
            continue;
        }
        let dir = entry.path();
        let Ok(status_text) = fs::read_to_string(dir.join("status")) else {
            continue;
        };
        if let Some(mut sample) = parse_proc_status(&status_text) {
            sample.name = resolve_group_name(&dir, &sample.name);
            samples.push(sample);
        }
    }

    aggregate_consumers(
        &samples,
        zram_used_bytes,
        zram_mem_used_total,
        zram_orig_data_size,
        disk_swap_used_bytes,
    )
}

pub fn aggregate_consumers(
    samples: &[ProcessStatusSample],
    zram_used_bytes: u64,
    zram_mem_used_total: u64,
    zram_orig_data_size: u64,
    disk_swap_used_bytes: u64,
) -> Vec<AppMemoryConsumer> {
    let mut grouped: HashMap<String, (usize, u64, u64)> = HashMap::new();
    for s in samples {
        let entry = grouped.entry(s.name.clone()).or_insert((0, 0, 0));
        entry.0 += 1;
        entry.1 = entry.1.saturating_add(s.rss_bytes);
        entry.2 = entry.2.saturating_add(s.swap_bytes);
    }

    let total_swap_used = zram_used_bytes.saturating_add(disk_swap_used_bytes);
    let zram_share = if total_swap_used > 0 {
        (zram_used_bytes as f64 / total_swap_used as f64).clamp(0.0, 1.0)
    } else if zram_mem_used_total > 0 {
        1.0
    } else {
        0.0
    };
    // Live compression factor = physical RAM per uncompressed byte stored in ZRAM
    let compr_factor = if zram_orig_data_size > 0 && zram_mem_used_total > 0 {
        (zram_mem_used_total as f64 / zram_orig_data_size as f64).clamp(0.05, 1.0)
    } else {
        0.35
    };

    let mut result: Vec<AppMemoryConsumer> = grouped
        .into_iter()
        .map(|(app_name, (process_count, rss_bytes, swap_bytes))| {
            let zram_logical = (swap_bytes as f64 * zram_share).round() as u64;
            let zram_in_ram_est_bytes = (zram_logical as f64 * compr_factor).round() as u64;
            let disk_swap_est_bytes = swap_bytes.saturating_sub(zram_logical);
            AppMemoryConsumer {
                app_name,
                process_count,
                rss_bytes,
                swap_bytes,
                zram_in_ram_est_bytes,
                disk_swap_est_bytes,
            }
        })
        .collect();

    sort_consumers(&mut result, ConsumerSort::PhysicalRam);
    result
}

pub fn sort_consumers(items: &mut [AppMemoryConsumer], sort: ConsumerSort) {
    items.sort_by(|a, b| match sort {
        ConsumerSort::PhysicalRam => b
            .rss_bytes
            .cmp(&a.rss_bytes)
            .then_with(|| b.swap_bytes.cmp(&a.swap_bytes))
            .then_with(|| a.app_name.cmp(&b.app_name)),
        ConsumerSort::Swapped => b
            .swap_bytes
            .cmp(&a.swap_bytes)
            .then_with(|| b.rss_bytes.cmp(&a.rss_bytes))
            .then_with(|| a.app_name.cmp(&b.app_name)),
        ConsumerSort::Combined => b
            .total_footprint_bytes()
            .cmp(&a.total_footprint_bytes())
            .then_with(|| a.app_name.cmp(&b.app_name)),
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_proc_status_rss_and_swap() {
        let sample = "\
Name:\tfirefox
Umask:\t0022
VmSize:\t4123456 kB
VmRSS:\t 512000 kB
VmSwap:\t 204800 kB
Threads:\t42
";
        let parsed = parse_proc_status(sample).expect("should parse firefox status");
        assert_eq!(parsed.name, "firefox");
        assert_eq!(parsed.rss_bytes, 512_000 * 1024);
        assert_eq!(parsed.swap_bytes, 204_800 * 1024);
    }

    #[test]
    fn ignores_kernel_threads_without_vm_fields() {
        let sample = "Name:\tkworker/0:1\nState:\tI (idle)\nThreads:\t1\n";
        assert!(parse_proc_status(sample).is_none());
    }

    #[test]
    fn aggregates_and_estimates_zram_compressed_ram_cost() {
        let samples = vec![
            ProcessStatusSample {
                name: "firefox".to_string(),
                rss_bytes: 500 * 1024 * 1024,
                swap_bytes: 300 * 1024 * 1024,
            },
            ProcessStatusSample {
                name: "firefox".to_string(),
                rss_bytes: 250 * 1024 * 1024,
                swap_bytes: 0,
            },
            ProcessStatusSample {
                name: "rustc".to_string(),
                rss_bytes: 1024 * 1024 * 1024,
                swap_bytes: 0,
            },
        ];
        // 100% ZRAM swap with exact 3:1 compression (mem_used = 1 GiB, orig = 3 GiB)
        let list = aggregate_consumers(
            &samples,
            3 * 1024 * 1024 * 1024,
            1024 * 1024 * 1024,
            3 * 1024 * 1024 * 1024,
            0,
        );
        assert_eq!(list.len(), 2);
        assert_eq!(list[0].app_name, "rustc");
        assert_eq!(list[1].app_name, "firefox");
        assert_eq!(list[1].process_count, 2);
        assert_eq!(list[1].rss_bytes, 750 * 1024 * 1024);
        assert_eq!(list[1].swap_bytes, 300 * 1024 * 1024);
        // 300 MiB swapped at 3:1 compression -> ~100 MiB actual RAM inside ZRAM
        assert_eq!(list[1].zram_in_ram_est_bytes, 100 * 1024 * 1024);
        assert_eq!(list[1].disk_swap_est_bytes, 0);
    }
}
