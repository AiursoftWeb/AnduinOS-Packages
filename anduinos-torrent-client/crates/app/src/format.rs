// SPDX-License-Identifier: GPL-3.0-or-later

use crate::i18n::{i18n, i18n_f};

pub fn format_bytes(bytes: i64) -> String {
    if bytes <= 0 {
        return "0 B".to_string();
    }
    const UNITS: [&str; 5] = ["B", "KiB", "MiB", "GiB", "TiB"];
    let mut value = bytes as f64;
    let mut idx = 0;
    while value >= 1024.0 && idx < UNITS.len() - 1 {
        value /= 1024.0;
        idx += 1;
    }
    if idx == 0 {
        format!("{bytes} B")
    } else if value >= 100.0 {
        format!("{value:.0} {}", UNITS[idx])
    } else if value >= 10.0 {
        format!("{value:.1} {}", UNITS[idx])
    } else {
        format!("{value:.2} {}", UNITS[idx])
    }
}

pub fn format_speed(bytes_per_sec: i64) -> String {
    if bytes_per_sec <= 0 {
        return "0 B/s".to_string();
    }
    format!("{}/s", format_bytes(bytes_per_sec))
}

pub fn format_eta(secs: i64) -> String {
    if secs < 0 {
        return "∞".to_string();
    }
    if secs == 0 {
        return i18n("Done");
    }
    let days = secs / 86400;
    let hours = (secs % 86400) / 3600;
    let mins = (secs % 3600) / 60;
    let s = secs % 60;

    if days > 0 {
        let days_s = days.to_string();
        let hours_s = hours.to_string();
        i18n_f("{days}d {hours}h", &[("days", &days_s), ("hours", &hours_s)])
    } else if hours > 0 {
        let hours_s = hours.to_string();
        let mins_s = mins.to_string();
        i18n_f(
            "{hours}h {mins}m",
            &[("hours", &hours_s), ("mins", &mins_s)],
        )
    } else if mins > 0 {
        let mins_s = mins.to_string();
        let secs_s = s.to_string();
        i18n_f("{mins}m {secs}s", &[("mins", &mins_s), ("secs", &secs_s)])
    } else {
        let secs_s = s.to_string();
        i18n_f("{secs}s", &[("secs", &secs_s)])
    }
}

pub fn format_percent(progress: f64) -> String {
    let pct = (progress.clamp(0.0, 1.0)) * 100.0;
    if pct >= 99.95 {
        "100%".to_string()
    } else {
        format!("{pct:.1}%")
    }
}

/// Strips a redundant leading `<torrent_name>/` folder prefix from multi-file paths
/// so narrow file lists stay readable while preserving nested subdirectories.
pub fn display_torrent_file_path<'a>(torrent_name: &str, file_path: &'a str) -> &'a str {
    if !torrent_name.is_empty() {
        if let Some(rest) = file_path.strip_prefix(torrent_name) {
            if let Some(rel) = rest.strip_prefix('/').or_else(|| rest.strip_prefix('\\')) {
                if !rel.is_empty() {
                    return rel;
                }
            }
        }
    }
    file_path
}

/// Returns the user-visible target download size for a torrent: uses `total_wanted`
/// when available (so selective skipping matches progress and totals consistently),
/// falling back to `total_size` when metadata is still pending or all files are skipped.
pub fn effective_target_size(total_wanted: i64, total_size: i64) -> i64 {
    if total_wanted > 0 {
        total_wanted
    } else {
        total_size.max(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_format_helpers() {
        assert_eq!(format_bytes(-10), "0 B");
        assert_eq!(format_bytes(0), "0 B");
        assert_eq!(format_bytes(512), "512 B");
        assert_eq!(format_bytes(1536), "1.50 KiB");
        assert_eq!(format_bytes(1024 * 1024 * 12), "12.0 MiB");
        assert_eq!(format_bytes(1024 * 1024 * 150), "150 MiB");
        assert_eq!(format_speed(-1), "0 B/s");
        assert_eq!(format_speed(0), "0 B/s");
        assert_eq!(format_speed(2048), "2.00 KiB/s");
        // Ensure aggregate speeds above i32::MAX do not wrap negative
        assert_eq!(format_speed(3 * 1024 * 1024 * 1024_i64), "3.00 GiB/s");
        assert_eq!(format_eta(-1), "∞");
        assert_eq!(format_eta(0), "Done");
        assert_eq!(format_eta(45), "45s");
        assert_eq!(format_eta(125), "2m 5s");
        assert_eq!(format_eta(3665), "1h 1m");
        assert_eq!(format_eta(90000), "1d 1h");
        assert_eq!(format_percent(-0.5), "0.0%");
        assert_eq!(format_percent(0.725), "72.5%");
        assert_eq!(format_percent(0.9994), "99.9%");
        assert_eq!(format_percent(1.0), "100%");
        assert_eq!(format_percent(1.5), "100%");
        assert_eq!(
            display_torrent_file_path("AnduinOS-QA", "AnduinOS-QA/README.txt"),
            "README.txt"
        );
        assert_eq!(
            display_torrent_file_path("AnduinOS-QA", "AnduinOS-QA/sub/file.bin"),
            "sub/file.bin"
        );
        assert_eq!(
            display_torrent_file_path("AnduinOS-QA", "OtherDir/file.bin"),
            "OtherDir/file.bin"
        );
        assert_eq!(
            display_torrent_file_path("Single.iso", "Single.iso"),
            "Single.iso"
        );
        assert_eq!(effective_target_size(8_000_000, 12_000_000), 8_000_000);
        assert_eq!(effective_target_size(0, 12_000_000), 12_000_000);
        assert_eq!(effective_target_size(-1, -5), 0);
    }
}
