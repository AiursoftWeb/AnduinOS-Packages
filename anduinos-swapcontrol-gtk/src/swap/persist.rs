//! Persistence layer: writes declarative config files read by vendor services.
//!
//! Strategy:
//!   - sysctl → /etc/sysctl.d/90-anduinos-swapcontrol.conf (sysctl.rs)
//!   - zram   → /etc/default/anduinos-zram → systemctl restart anduinos-zram.service
//!   - zswap  → /etc/default/anduinos-zswap → systemctl restart anduinos-zswap.service
//!
//! The GUI does NOT write systemd units or call zramctl/mkswap/swapon directly.
//! The vendor package (anduinos-swap-config) owns all execution logic via its
//! setup-zram.sh / setup-zswap.sh scripts.

use super::exec;
use crate::config;
use crate::i18n::{i18n, i18n_fmt};
use std::path::Path;

/// Path to the old GUI-generated systemd unit (pre-2.1 migration).
/// Removed on first run of the new persist_zram.
const LEGACY_ZRAM_UNIT: &str = "/etc/systemd/system/anduinos-zram.service";
/// Path to the old GUI-generated zswap unit (pre-2.1 migration).
/// Removed on first run of the new persist_zswap.
const LEGACY_ZSWAP_UNIT: &str = "/etc/systemd/system/anduinos-zswap.service";

fn remove_legacy_unit(path: &str) -> Result<(), String> {
    if !Path::new(path).exists() {
        return Ok(());
    }

    exec::run_helper("rm", &["-f", path])
        .map(|_| ())
        .map_err(|e| i18n_fmt(&i18n("Failed to remove legacy unit {0}: {1}"), &[&path, &e]))
}

fn run_systemctl(args: &[&str]) -> Result<(), String> {
    exec::run_helper("systemctl", args)
        .map(|_| ())
        .map_err(|e| i18n_fmt(&i18n("systemctl {0} failed: {1}"), &[&args.join(" "), &e]))
}

fn build_zram_helper_args(devices: &[(u64, String, i32)]) -> Vec<String> {
    if devices.is_empty() {
        vec!["disable".to_string()]
    } else {
        devices
            .iter()
            .map(|(size_mb, algo, priority)| format!("{size_mb}:{algo}:{priority}"))
            .collect()
    }
}

fn build_zswap_helper_args(
    enabled: bool,
    compressor: &str,
    max_pool_percent: u8,
    accept_threshold: u8,
    shrinker: bool,
) -> Vec<String> {
    vec![
        if enabled { "yes" } else { "no" }.to_string(),
        compressor.to_string(),
        max_pool_percent.to_string(),
        accept_threshold.to_string(),
        if shrinker { "Y" } else { "N" }.to_string(),
    ]
}

// ─── Zram persistence ───────────────────────────────────────────────────────

/// Write /etc/default/anduinos-zram via the structured Polkit helper so the
/// vendor service reads validated user settings.
/// If `devices` is empty, writes ZRAM_ENABLED=no to disable zram entirely.
///
/// Also cleans up legacy artifacts from the old system (GUI-generated systemd
/// unit at /etc/systemd/system/anduinos-zram.service and any service mask).
pub fn persist_zram(devices: &[(u64, String, i32)]) -> Result<String, String> {
    // devices: Vec<(size_mb, algorithm, priority)>

    // ── Migration: clean up legacy GUI-generated unit and unmask ─────────
    remove_legacy_unit(LEGACY_ZRAM_UNIT)?;

    // ── Persist validated structured config via Polkit helper ───────────
    let arg_strings = build_zram_helper_args(devices);
    let arg_refs: Vec<&str> = arg_strings.iter().map(String::as_str).collect();
    exec::run_helper("write-zram-config", &arg_refs)?;

    // ── Activate ────────────────────────────────────────────────────────
    let has_vendor_service = Path::new(config::VENDOR_ZRAM_SERVICE).exists();
    if !has_vendor_service {
        return Err(i18n(
            "The package 'anduinos-swap-config' is not installed.\n\nZram changes cannot be applied or persisted without it.\nInstall 'anduinos-swap-config' to manage zram from this GUI.",
        ));
    }

    // The vendor unit is Type=oneshot, so `stop` would only mark it inactive.
    // We must restart it so setup-zram.sh re-runs, tears down old devices,
    // and applies the new enabled/disabled config.
    run_systemctl(&["daemon-reload"])?;
    run_systemctl(&["unmask", "anduinos-zram.service"])?;
    run_systemctl(&["enable", "anduinos-zram.service"])?;
    run_systemctl(&["restart", "anduinos-zram.service"])?;

    if devices.is_empty() {
        Ok(i18n("Zram persistence disabled"))
    } else {
        Ok(i18n("Zram persistence enabled"))
    }
}

// ─── Zswap persistence ───────────────────────────────────────────────────────

/// Write /etc/default/anduinos-zswap so the vendor service reads user settings.
/// If `enabled` is false, writes ZSWAP_ENABLED=no and restarts the vendor
/// oneshot service so the disabled state is applied immediately.
///
/// The config uses the same shell-sourceable format as the zram config,
/// consumed by setup-zswap.sh from the anduinos-swap-config package.
/// Also removes the old GUI-generated /etc/systemd/system/anduinos-zswap.service
/// so upgrades switch cleanly to the vendor unit in /usr/lib.
pub fn persist_zswap(
    enabled: bool,
    compressor: &str,
    max_pool_percent: u8,
    accept_threshold: u8,
    shrinker: bool,
) -> Result<String, String> {
    remove_legacy_unit(LEGACY_ZSWAP_UNIT)?;

    let arg_strings = build_zswap_helper_args(
        enabled,
        compressor,
        max_pool_percent,
        accept_threshold,
        shrinker,
    );
    let arg_refs: Vec<&str> = arg_strings.iter().map(String::as_str).collect();
    exec::run_helper("write-zswap-config", &arg_refs)?;

    let has_vendor_service = Path::new(config::VENDOR_ZSWAP_SERVICE).exists();
    if !has_vendor_service {
        return Err(i18n(
            "The package 'anduinos-swap-config' is not installed.\n\nZswap changes cannot be applied or persisted without it.\nInstall 'anduinos-swap-config' to manage zswap from this GUI.",
        ));
    }

    // The vendor unit is Type=oneshot, so `stop` would not write enabled=0 to
    // sysfs. Restarting re-runs setup-zswap.sh and applies ZSWAP_ENABLED=no.
    run_systemctl(&["daemon-reload"])?;
    run_systemctl(&["unmask", "anduinos-zswap.service"])?;
    run_systemctl(&["enable", "anduinos-zswap.service"])?;
    run_systemctl(&["restart", "anduinos-zswap.service"])?;

    if enabled {
        Ok(i18n("Zswap persistence enabled"))
    } else {
        Ok(i18n("Zswap persistence disabled"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zram_helper_args_disable_when_empty() {
        assert_eq!(build_zram_helper_args(&[]), vec!["disable"]);
    }

    #[test]
    fn zram_helper_args_encode_multi_device_specs() {
        let devices = vec![
            (8192, "lz4".to_string(), 100),
            (4096, "zstd".to_string(), -2),
        ];
        assert_eq!(
            build_zram_helper_args(&devices),
            vec!["8192:lz4:100", "4096:zstd:-2"]
        );
    }

    #[test]
    fn zswap_helper_args_encode_typed_fields() {
        assert_eq!(
            build_zswap_helper_args(true, "lz4", 20, 90, true),
            vec!["yes", "lz4", "20", "90", "Y"]
        );
        assert_eq!(
            build_zswap_helper_args(false, "zstd", 35, 80, false),
            vec!["no", "zstd", "35", "80", "N"]
        );
    }
}
